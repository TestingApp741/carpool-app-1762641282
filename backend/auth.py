import logging
from datetime import datetime, timedelta
from functools import wraps
from typing import Optional, Dict, Any

from flask import (
    Blueprint, request, jsonify, current_app, session, redirect, url_for
)
from werkzeug.security import generate_password_hash, check_password_hash
import jwt

from app import oauth, db
from models import User, UserVerification, MFADevice
from utils.email import send_verification_email
from utils.mfa import verify_totp_token, generate_mfa_secret, send_mfa_code_sms
from utils.validation import validate_email, validate_password_strength, validate_phone_number

auth_bp = Blueprint('auth', __name__, url_prefix='/auth')
logger = logging.getLogger(__name__)


class AuthService:
    @staticmethod
    def register(data: Dict[str, Any]) -> Dict[str, Any]:
        email = data.get('email')
        phone = data.get('phone')
        password = data.get('password')
        oauth_provider = data.get('oauth_provider')
        oauth_token = data.get('oauth_token')

        if oauth_provider:
            # OAuth registration flow
            user_info = AuthService._validate_oauth_token(oauth_provider, oauth_token)
            if not user_info:
                logger.warning("OAuth token validation failed for provider %s", oauth_provider)
                return {'error': 'Invalid OAuth token'}, 400
            email = user_info.get('email')
            if not email:
                return {'error': 'OAuth provider did not return email'}, 400
            existing_user = User.query.filter_by(email=email).first()
            if existing_user:
                return {'error': 'User already exists'}, 409
            user = User(
                email=email,
                name=user_info.get('name'),
                oauth_provider=oauth_provider,
                oauth_id=user_info.get('id'),
                verified=True,
                created_at=datetime.utcnow()
            )
            db.session.add(user)
            db.session.commit()
            logger.info("User registered via OAuth: %s", email)
            return {'message': 'User registered successfully via OAuth'}, 201

        # Traditional registration flow
        if not email or not password:
            return {'error': 'Email and password are required'}, 400
        if not validate_email(email):
            return {'error': 'Invalid email format'}, 400
        if not validate_password_strength(password):
            return {'error': 'Password does not meet strength requirements'}, 400
        if phone and not validate_phone_number(phone):
            return {'error': 'Invalid phone number format'}, 400

        existing_user = User.query.filter((User.email == email) | (User.phone == phone)).first()
        if existing_user:
            return {'error': 'User with given email or phone already exists'}, 409

        hashed_password = generate_password_hash(password)
        user = User(
            email=email,
            phone=phone,
            password_hash=hashed_password,
            verified=False,
            created_at=datetime.utcnow()
        )
        db.session.add(user)
        db.session.commit()

        # Create verification record and send verification email
        verification = UserVerification(user_id=user.id, token=UserVerification.generate_token())
        db.session.add(verification)
        db.session.commit()
        send_verification_email(user.email, verification.token)

        logger.info("User registered: %s", email)
        return {'message': 'User registered successfully. Please verify your email.'}, 201

    @staticmethod
    def login(data: Dict[str, Any]) -> Dict[str, Any]:
        email = data.get('email')
        password = data.get('password')
        oauth_provider = data.get('oauth_provider')
        oauth_token = data.get('oauth_token')
        mfa_token = data.get('mfa_token')

        if oauth_provider:
            user_info = AuthService._validate_oauth_token(oauth_provider, oauth_token)
            if not user_info:
                logger.warning("OAuth token validation failed for login with provider %s", oauth_provider)
                return {'error': 'Invalid OAuth token'}, 400
            user = User.query.filter_by(email=user_info.get('email')).first()
            if not user:
                return {'error': 'User not found'}, 404
            if not user.verified:
                return {'error': 'User email not verified'}, 403
            # OAuth users bypass password check
        else:
            if not email or not password:
                return {'error': 'Email and password are required'}, 400
            user = User.query.filter_by(email=email).first()
            if not user or not check_password_hash(user.password_hash, password):
                logger.warning("Failed login attempt for email: %s", email)
                return {'error': 'Invalid email or password'}, 401
            if not user.verified:
                return {'error': 'User email not verified'}, 403

        # MFA enforcement
        if user.mfa_enabled:
            if not mfa_token:
                return {'mfa_required': True, 'message': 'Multi-factor authentication token required'}, 401
            if not AuthService._verify_mfa(user, mfa_token):
                logger.warning("Invalid MFA token for user %s", user.email)
                return {'error': 'Invalid multi-factor authentication token'}, 401

        token = AuthService._generate_jwt(user)
        logger.info("User logged in: %s", user.email)
        return {'token': token, 'user': user.to_dict()}

    @staticmethod
    def logout() -> Dict[str, Any]:
        session.clear()
        logger.info("User logged out")
        return {'message': 'Logged out successfully'}

    @staticmethod
    def verify_email(token: str) -> Dict[str, Any]:
        verification = UserVerification.query.filter_by(token=token, used=False).first()
        if not verification or verification.is_expired():
            logger.warning("Invalid or expired verification token used: %s", token)
            return {'error': 'Invalid or expired verification token'}, 400
        user = User.query.get(verification.user_id)
        if not user:
            return {'error': 'User not found'}, 404
        user.verified = True
        verification.used = True
        verification.used_at = datetime.utcnow()
        db.session.commit()
        logger.info("User email verified: %s", user.email)
        return {'message': 'Email verified successfully'}

    @staticmethod
    def get_profile(user_id: int) -> Optional[Dict[str, Any]]:
        user = User.query.get(user_id)
        if not user:
            return None
        return user.to_dict()

    @staticmethod
    def update_profile(user_id: int, data: Dict[str, Any]) -> Dict[str, Any]:
        user = User.query.get(user_id)
        if not user:
            return {'error': 'User not found'}, 404

        name = data.get('name')
        phone = data.get('phone')
        preferences = data.get('preferences')

        if phone and not validate_phone_number(phone):
            return {'error': 'Invalid phone number format'}, 400

        if name:
            user.name = name
        if phone:
            user.phone = phone
        if preferences:
            user.preferences = preferences

        db.session.commit()
        logger.info("User profile updated: %s", user.email)
        return {'message': 'Profile updated successfully', 'user': user.to_dict()}

    @staticmethod
    def enable_mfa(user_id: int) -> Dict[str, Any]:
        user = User.query.get(user_id)
        if not user:
            return {'error': 'User not found'}, 404

        if user.mfa_enabled:
            return {'error': 'MFA already enabled'}, 400

        secret = generate_mfa_secret()
        mfa_device = MFADevice(user_id=user.id, secret=secret, created_at=datetime.utcnow())
        db.session.add(mfa_device)
        db.session.commit()

        # Provide QR code URL or secret for user to configure their authenticator app
        qr_code_url = f"otpauth://totp/CarpoolApp:{user.email}?secret={secret}&issuer=CarpoolApp"
        logger.info("MFA enabled for user: %s", user.email)
        return {'message': 'MFA enabled', 'qr_code_url': qr_code_url}

    @staticmethod
    def disable_mfa(user_id: int) -> Dict[str, Any]:
        user = User.query.get(user_id)
        if not user:
            return {'error': 'User not found'}, 404

        if not user.mfa_enabled:
            return {'error': 'MFA not enabled'}, 400

        MFADevice.query.filter_by(user_id=user.id).delete()
        user.mfa_enabled = False
        db.session.commit()
        logger.info("MFA disabled for user: %s", user.email)
        return {'message': 'MFA disabled'}

    @staticmethod
    def _validate_oauth_token(provider: str, token: str) -> Optional[Dict[str, Any]]:
        try:
            oauth_client = oauth.create_client(provider)
            resp = oauth_client.get('userinfo', token=token)
            if resp.ok:
                return resp.json()
            logger.error("OAuth userinfo request failed: %s", resp.text)
        except Exception as e:
            logger.exception("Exception during OAuth token validation: %s", e)
        return None

    @staticmethod
    def _generate_jwt(user: User) -> str:
        payload = {
            'user_id': user.id,
            'email': user.email,
            'exp': datetime.utcnow() + timedelta(hours=current_app.config.get('JWT_EXPIRATION_HOURS', 24)),
            'iat': datetime.utcnow()
        }
        token = jwt.encode(payload, current_app.config['JWT_SECRET_KEY'], algorithm='HS256')
        return token

    @staticmethod
    def _verify_mfa(user: User, token: str) -> bool:
        mfa_device = MFADevice.query.filter_by(user_id=user.id).first()
        if not mfa_device:
            return False
        return verify_totp_token(mfa_device.secret, token)


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        auth_header = request.headers.get('Authorization', None)
        if not auth_header or not auth_header.startswith('Bearer '):
            return jsonify({'error': 'Authorization header missing or invalid'}), 401
        token = auth_header.split(' ')[1]
        try:
            payload = jwt.decode(token, current_app.config['JWT_SECRET_KEY'], algorithms=['HS256'])
            user = User.query.get(payload['user_id'])
            if not user:
                return jsonify({'error': 'User not found'}), 401
            # Attach user to request context for downstream use
            request.user = user
        except jwt.ExpiredSignatureError:
            return jsonify({'error': 'Token expired'}), 401
        except jwt.InvalidTokenError:
            return jsonify({'error': 'Invalid token'}), 401
        return f(*args, **kwargs)
    return decorated_function


def mfa_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user = getattr(request, 'user', None)
        if not user:
            return jsonify({'error': 'User context missing'}), 401
        if user.mfa_enabled:
            mfa_token = request.headers.get('X-MFA-Token')
            if not mfa_token or not AuthService._verify_mfa(user, mfa_token):
                return jsonify({'error': 'Multi-factor authentication required or invalid token'}), 401
        return f(*args, **kwargs)
    return decorated_function


@auth_bp.route('/register', methods=['POST'])
def register_route():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({'error': 'Invalid JSON payload'}), 400

    result, status = AuthService.register(data)
    return jsonify(result), status


@auth_bp.route('/login', methods=['POST'])
def login_route():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({'error': 'Invalid JSON payload'}), 400

    result = AuthService.login(data)
    if 'error' in result or 'mfa_required' in result:
        status_code = 401 if 'error' in result else 200
        return jsonify(result), status_code
    return jsonify(result), 200


@auth_bp.route('/logout', methods=['POST'])
@login_required
def logout_route():
    result = AuthService.logout()
    return jsonify(result), 200


@auth_bp.route('/verify-email/<token>', methods=['GET'])
def verify_email_route(token: str):
    result, status = AuthService.verify_email(token)
    if status != 200:
        return jsonify(result), status
    # Redirect to login page or confirmation page after successful verification
    return redirect(url_for('auth.login_route'))


@auth_bp.route('/profile', methods=['GET'])
@login_required
def get_profile_route():
    user = request.user
    profile = AuthService.get_profile(user.id)
    if not profile:
        return jsonify({'error': 'User not found'}), 404
    return jsonify({'user': profile}), 200


@auth_bp.route('/profile', methods=['PUT'])
@login_required
def update_profile_route():
    user = request.user
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({'error': 'Invalid JSON payload'}), 400

    result, status = AuthService.update_profile(user.id, data)
    return jsonify(result), status


@auth_bp.route('/mfa/enable', methods=['POST'])
@login_required
def enable_mfa_route():
    user = request.user
    result, status = AuthService.enable_mfa(user.id)
    return jsonify(result), status


@auth_bp.route('/mfa/disable', methods=['POST'])
@login_required
def disable_mfa_route():
    user = request.user
    result, status = AuthService.disable_mfa(user.id)
    return jsonify(result), status