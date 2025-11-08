import logging
from datetime import datetime, timedelta
from typing import List, Optional, Dict, Any

from backend.auth import get_current_user, User, AuthenticationError
from backend.notifications import NotificationService, NotificationError
from backend.users import UserService, UserNotFoundError
from backend.rides import RideRepository, Ride, RideRequest, RideStatus, RidePreference, RideBookingError

logger = logging.getLogger(__name__)


class RideService:
    def __init__(
        self,
        ride_repository: RideRepository,
        user_service: UserService,
        notification_service: NotificationService,
    ):
        self.ride_repository = ride_repository
        self.user_service = user_service
        self.notification_service = notification_service

    def post_ride(
        self,
        driver_id: int,
        origin: str,
        destination: str,
        departure_time: datetime,
        seats_available: int,
        preferences: Optional[Dict[str, Any]] = None,
    ) -> Ride:
        """
        Allows a driver to post a new ride with specified details and preferences.
        """
        if seats_available <= 0:
            logger.warning(f"Attempt to post ride with invalid seats_available={seats_available} by user {driver_id}")
            raise ValueError("Seats available must be greater than zero.")

        try:
            driver = self.user_service.get_user_by_id(driver_id)
        except UserNotFoundError:
            logger.error(f"Driver with id {driver_id} not found when posting ride.")
            raise

        ride_preferences = RidePreference.from_dict(preferences or {})

        ride = Ride(
            driver_id=driver.id,
            origin=origin,
            destination=destination,
            departure_time=departure_time,
            seats_available=seats_available,
            preferences=ride_preferences,
            status=RideStatus.ACTIVE,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        saved_ride = self.ride_repository.create_ride(ride)
        logger.info(f"Ride posted successfully by driver {driver_id} with ride id {saved_ride.id}")
        return saved_ride

    def search_rides(
        self,
        origin: Optional[str] = None,
        destination: Optional[str] = None,
        earliest_departure: Optional[datetime] = None,
        latest_departure: Optional[datetime] = None,
        seats_required: int = 1,
        preferences: Optional[Dict[str, Any]] = None,
        max_results: int = 50,
    ) -> List[Ride]:
        """
        Search for rides matching the given criteria.
        """
        if seats_required <= 0:
            logger.warning(f"Invalid seats_required={seats_required} in search_rides")
            raise ValueError("Seats required must be greater than zero.")

        filters = {
            "origin": origin,
            "destination": destination,
            "earliest_departure": earliest_departure,
            "latest_departure": latest_departure,
            "seats_required": seats_required,
            "preferences": RidePreference.from_dict(preferences or {}),
            "status": RideStatus.ACTIVE,
        }

        rides = self.ride_repository.search_rides(filters, max_results=max_results)
        logger.debug(f"Found {len(rides)} rides matching search criteria.")
        return rides

    def request_ride_booking(self, rider_id: int, ride_id: int, seats_requested: int = 1) -> RideRequest:
        """
        Allows a rider to request booking seats on a ride.
        """
        if seats_requested <= 0:
            logger.warning(f"Invalid seats_requested={seats_requested} by rider {rider_id} for ride {ride_id}")
            raise ValueError("Seats requested must be greater than zero.")

        try:
            rider = self.user_service.get_user_by_id(rider_id)
        except UserNotFoundError:
            logger.error(f"Rider with id {rider_id} not found when requesting booking.")
            raise

        ride = self.ride_repository.get_ride_by_id(ride_id)
        if not ride or ride.status != RideStatus.ACTIVE:
            logger.warning(f"Ride {ride_id} not found or not active for booking request by rider {rider_id}")
            raise RideBookingError("Ride not available for booking.")

        if seats_requested > ride.seats_available:
            logger.info(f"Rider {rider_id} requested {seats_requested} seats but only {ride.seats_available} available on ride {ride_id}")
            raise RideBookingError("Not enough seats available.")

        existing_request = self.ride_repository.get_ride_request(rider_id, ride_id)
        if existing_request and existing_request.status in {RideStatus.PENDING, RideStatus.APPROVED}:
            logger.info(f"Rider {rider_id} already has a pending or approved request for ride {ride_id}")
            raise RideBookingError("You already have a pending or approved booking request for this ride.")

        ride_request = RideRequest(
            ride_id=ride_id,
            rider_id=rider_id,
            seats_requested=seats_requested,
            status=RideStatus.PENDING,
            requested_at=datetime.utcnow(),
        )
        saved_request = self.ride_repository.create_ride_request(ride_request)

        # Notify driver asynchronously (fire and forget)
        try:
            self.notification_service.notify_driver_of_booking_request(ride.driver_id, saved_request)
            logger.info(f"Notification sent to driver {ride.driver_id} for booking request {saved_request.id}")
        except NotificationError as e:
            logger.error(f"Failed to notify driver {ride.driver_id} for booking request {saved_request.id}: {e}")

        return saved_request

    def respond_to_booking_request(
        self,
        driver_id: int,
        request_id: int,
        approve: bool,
    ) -> RideRequest:
        """
        Allows a driver to approve or reject a booking request.
        """
        ride_request = self.ride_repository.get_ride_request_by_id(request_id)
        if not ride_request:
            logger.warning(f"Booking request {request_id} not found for driver {driver_id}")
            raise RideBookingError("Booking request not found.")

        ride = self.ride_repository.get_ride_by_id(ride_request.ride_id)
        if not ride or ride.driver_id != driver_id:
            logger.warning(f"Driver {driver_id} unauthorized to respond to booking request {request_id}")
            raise RideBookingError("Unauthorized action.")

        if ride_request.status != RideStatus.PENDING:
            logger.info(f"Booking request {request_id} already responded with status {ride_request.status}")
            raise RideBookingError("Booking request already responded.")

        if approve:
            if ride_request.seats_requested > ride.seats_available:
                logger.info(f"Not enough seats available to approve booking request {request_id}")
                raise RideBookingError("Not enough seats available to approve the request.")

            ride.seats_available -= ride_request.seats_requested
            ride_request.status = RideStatus.APPROVED
            ride_request.responded_at = datetime.utcnow()
            self.ride_repository.update_ride(ride)
            logger.info(f"Booking request {request_id} approved by driver {driver_id}")
        else:
            ride_request.status = RideStatus.REJECTED
            ride_request.responded_at = datetime.utcnow()
            logger.info(f"Booking request {request_id} rejected by driver {driver_id}")

        updated_request = self.ride_repository.update_ride_request(ride_request)

        # Notify rider asynchronously
        try:
            self.notification_service.notify_rider_of_booking_response(
                ride_request.rider_id, updated_request
            )
            logger.info(f"Notification sent to rider {ride_request.rider_id} for booking response {request_id}")
        except NotificationError as e:
            logger.error(f"Failed to notify rider {ride_request.rider_id} for booking response {request_id}: {e}")

        return updated_request

    def cancel_ride(self, driver_id: int, ride_id: int) -> None:
        """
        Allows a driver to cancel a posted ride.
        """
        ride = self.ride_repository.get_ride_by_id(ride_id)
        if not ride:
            logger.warning(f"Ride {ride_id} not found for cancellation by driver {driver_id}")
            raise RideBookingError("Ride not found.")

        if ride.driver_id != driver_id:
            logger.warning(f"Driver {driver_id} unauthorized to cancel ride {ride_id}")
            raise RideBookingError("Unauthorized action.")

        if ride.status != RideStatus.ACTIVE:
            logger.info(f"Ride {ride_id} already cancelled or completed.")
            raise RideBookingError("Ride is not active and cannot be cancelled.")

        ride.status = RideStatus.CANCELLED
        ride.updated_at = datetime.utcnow()
        self.ride_repository.update_ride(ride)
        logger.info(f"Ride {ride_id} cancelled by driver {driver_id}")

        # Notify all riders with approved bookings asynchronously
        approved_requests = self.ride_repository.get_ride_requests_by_ride_and_status(
            ride_id, RideStatus.APPROVED
        )
        for request in approved_requests:
            try:
                self.notification_service.notify_rider_of_ride_cancellation(request.rider_id, ride)
                logger.info(f"Notification sent to rider {request.rider_id} about ride {ride_id} cancellation")
            except NotificationError as e:
                logger.error(f"Failed to notify rider {request.rider_id} about ride cancellation {ride_id}: {e}")

    def get_ride_details(self, ride_id: int) -> Ride:
        """
        Retrieves detailed information about a specific ride.
        """
        ride = self.ride_repository.get_ride_by_id(ride_id)
        if not ride:
            logger.warning(f"Ride {ride_id} not found when fetching details.")
            raise RideBookingError("Ride not found.")
        return ride

    def get_user_rides(self, user_id: int, role: str = "driver") -> List[Ride]:
        """
        Retrieves rides associated with a user either as a driver or rider.
        """
        if role == "driver":
            rides = self.ride_repository.get_rides_by_driver(user_id)
        elif role == "rider":
            rides = self.ride_repository.get_rides_by_rider(user_id)
        else:
            logger.error(f"Invalid role '{role}' specified for get_user_rides by user {user_id}")
            raise ValueError("Role must be either 'driver' or 'rider'.")
        logger.debug(f"Retrieved {len(rides)} rides for user {user_id} as {role}")
        return rides

    def rate_ride_participant(
        self,
        rater_id: int,
        ride_id: int,
        participant_id: int,
        rating: int,
        review: Optional[str] = None,
    ) -> None:
        """
        Allows a user to rate and review a participant (driver or rider) after a ride.
        """
        if rating < 1 or rating > 5:
            logger.warning(f"Invalid rating {rating} by user {rater_id} for participant {participant_id} on ride {ride_id}")
            raise ValueError("Rating must be between 1 and 5.")

        ride = self.ride_repository.get_ride_by_id(ride_id)
        if not ride:
            logger.warning(f"Ride {ride_id} not found for rating by user {rater_id}")
            raise RideBookingError("Ride not found.")

        # Verify that rater and participant were part of the ride
        if rater_id not in {ride.driver_id} and not self.ride_repository.is_rider_in_ride(rater_id, ride_id):
            logger.warning(f"User {rater_id} not part of ride {ride_id} attempting to rate participant {participant_id}")
            raise RideBookingError("You were not part of this ride.")

        if participant_id not in {ride.driver_id} and not self.ride_repository.is_rider_in_ride(participant_id, ride_id):
            logger.warning(f"Participant {participant_id} not part of ride {ride_id} for rating by user {rater_id}")
            raise RideBookingError("Participant was not part of this ride.")

        self.ride_repository.save_rating(
            ride_id=ride_id,
            rater_id=rater_id,
            participant_id=participant_id,
            rating=rating,
            review=review,
            created_at=datetime.utcnow(),
        )
        logger.info(f"User {rater_id} rated participant {participant_id} with {rating} stars on ride {ride_id}")

    def match_rides_for_rider(
        self,
        rider_id: int,
        origin: str,
        destination: str,
        desired_departure: datetime,
        seats_required: int = 1,
        preferences: Optional[Dict[str, Any]] = None,
        max_results: int = 10,
    ) -> List[Ride]:
        """
        Intelligent matching algorithm to find best rides for a rider based on route overlap,
        timing, preferences, and past ratings.
        """
        # Step 1: Search rides with basic filters
        earliest_departure = desired_departure - timedelta(hours=1)
        latest_departure = desired_departure + timedelta(hours=1)

        candidate_rides = self.search_rides(
            origin=origin,
            destination=destination,
            earliest_departure=earliest_departure,
            latest_departure=latest_departure,
            seats_required=seats_required,
            preferences=preferences,
            max_results=100,
        )

        # Step 2: Score rides based on matching criteria
        scored_rides = []
        for ride in candidate_rides:
            score = 0

            # Route overlap heuristic (simple string match or geospatial proximity could be used)
            if ride.origin.lower() == origin.lower():
                score += 30
            if ride.destination.lower() == destination.lower():
                score += 30

            # Timing proximity
            time_diff = abs((ride.departure_time - desired_departure).total_seconds())
            if time_diff <= 1800:  # within 30 minutes
                score += 20
            elif time_diff <= 3600:  # within 1 hour
                score += 10

            # Preferences matching
            ride_prefs = ride.preferences or RidePreference()
            requested_prefs = RidePreference.from_dict(preferences or {})
            pref_match_score = ride_prefs.match_score(requested_prefs)
            score += pref_match_score

            # Past ratings of driver (normalized to 20 points)
            try:
                driver_rating = self.user_service.get_user_rating(ride.driver_id)
                score += min(driver_rating * 4, 20)  # scale 1-5 rating to 4-20 points
            except UserNotFoundError:
                logger.warning(f"Driver {ride.driver_id} not found when scoring ride {ride.id}")
                score += 0

            scored_rides.append((score, ride))

        # Step 3: Sort rides by score descending and return top results
        scored_rides.sort(key=lambda x: x[0], reverse=True)
        top_rides = [ride for _, ride in scored_rides[:max_results]]

        logger.info(f"Matched {len(top_rides)} rides for rider {rider_id} with origin {origin} and destination {destination}")
        return top_rides