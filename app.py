from flask import Flask, jsonify, send_from_directory, request
from pathlib import Path
import os
import sys
import argparse
import socket
import logging

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

# Initialize Flask app
app = Flask(__name__)

# Configure JSON responses
app.config['JSONIFY_PRETTYPRINT_REGULAR'] = True


# Register blueprints for modular route handling
# Assuming blueprints are implemented in their respective modules
# Import statements would look like:
# from auth.routes import auth_bp
# from rides.routes import rides_bp
# from matching.routes import matching_bp
# from notifications.routes import notifications_bp
# from payments.routes import payments_bp
# from reviews.routes import reviews_bp
# from chat.routes import chat_bp
# from admin.routes import admin_bp

# For demonstration, we will simulate blueprint registration with dummy blueprints
from flask import Blueprint

auth_bp = Blueprint('auth', __name__, url_prefix='/auth')
rides_bp = Blueprint('rides', __name__, url_prefix='/rides')
matching_bp = Blueprint('matching', __name__, url_prefix='/matching')
notifications_bp = Blueprint('notifications', __name__, url_prefix='/notifications')
payments_bp = Blueprint('payments', __name__, url_prefix='/payments')
reviews_bp = Blueprint('reviews', __name__, url_prefix='/reviews')
chat_bp = Blueprint('chat', __name__, url_prefix='/chat')
admin_bp = Blueprint('admin', __name__, url_prefix='/admin')


# Example route for auth blueprint
@auth_bp.route('/login', methods=['POST'])
def login():
    # Placeholder for actual login logic
    data = request.json or {}
    username = data.get('username')
    password = data.get('password')
    if not username or not password:
        return jsonify({"error": "Missing username or password"}), 400
    # Here would be authentication logic
    # For demo, accept any username/password
    return jsonify({"message": f"User {username} logged in successfully"}), 200


# Register blueprints with the app
app.register_blueprint(auth_bp)
app.register_blueprint(rides_bp)
app.register_blueprint(matching_bp)
app.register_blueprint(notifications_bp)
app.register_blueprint(payments_bp)
app.register_blueprint(reviews_bp)
app.register_blueprint(chat_bp)
app.register_blueprint(admin_bp)


# OAuth and authentication configuration placeholder
# In a real app, this would configure OAuth providers, multi-factor auth, etc.
def configure_oauth(app):
    # Example: app.config['OAUTH_CREDENTIALS'] = {...}
    # Setup OAuth clients here
    pass


configure_oauth(app)


# Serve the generated smoke-test HTML at '/'
@app.route('/')
def serve_index():
    base_dir = Path(__file__).resolve().parent
    filename = 'test_index.html'
    file_path = base_dir / filename
    if not file_path.is_file():
        return (
            "<h1>Smoke Test Page Not Found</h1>"
            "<p>Please ensure 'test_index.html' exists in the application directory.</p>",
            404,
        )
    return send_from_directory(base_dir, filename)


# Health/status endpoint
@app.route('/api/health', methods=['GET'])
def health_check():
    return jsonify({"status": "ok"}), 200


def find_free_port():
    """Find a free port on localhost."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('', 0))
        return s.getsockname()[1]


def parse_cli_args():
    parser = argparse.ArgumentParser(description="Run the Carpool Flask server.")
    parser.add_argument(
        '--host',
        type=str,
        default='0.0.0.0',
        help='Host to listen on (default: 0.0.0.0)',
    )
    parser.add_argument(
        '--port',
        type=int,
        default=None,
        help='Port to listen on (default: env PREVIEW_SERVER_PORT or PORT or random free port)',
    )
    args, unknown = parser.parse_known_args()
    return args


def get_port_from_env():
    for env_var in ['PREVIEW_SERVER_PORT', 'PORT']:
        port_str = os.getenv(env_var)
        if port_str:
            try:
                port = int(port_str)
                if 1 <= port <= 65535:
                    return port
            except ValueError:
                pass
    return None


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format='[%(asctime)s] %(levelname)s in %(module)s: %(message)s',
    )
    args = parse_cli_args()
    host = args.host
    port = args.port or get_port_from_env() or find_free_port()

    logging.info(f"Starting Carpool Flask server on {host}:{port}")
    try:
        app.run(host=host, port=port, debug=False)
    except Exception as e:
        logging.error(f"Failed to start server: {e}")
        sys.exit(1)