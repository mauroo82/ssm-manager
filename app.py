import time
import webview
from flask import Flask, render_template, jsonify, request
import threading
from aws_manager import AWSManager
import logging
from security import API_TOKEN, TOKEN_QUERY_PARAM, init_security

# Local address of the embedded Flask server. Must stay on the loopback
# interface (never 0.0.0.0): the API can start sessions on AWS instances.
SERVER_HOST = '127.0.0.1'
SERVER_PORT = 5000

# Setup Flask
# Debug mode is intentionally NOT enabled: the Werkzeug debugger allows
# arbitrary code execution from the browser and must never run in this app.
app = Flask(__name__)
aws_manager = AWSManager()

# Store active connections
active_connections = []

# Configure detailed logging
logging.basicConfig(
    level=logging.DEBUG,
    format='%(asctime)s - %(name)s - %(levelname)s - [%(filename)s:%(lineno)d] - %(message)s',
    handlers=[
        logging.FileHandler('app.log'),
        logging.StreamHandler()
    ]
)

# Set specific log levels for different components
logging.getLogger('werkzeug').setLevel(logging.INFO)
logging.getLogger('boto3').setLevel(logging.WARNING)
logging.getLogger('botocore').setLevel(logging.WARNING)
logging.getLogger('urllib3').setLevel(logging.WARNING)

# Protect the local API (Host allow-list + per-session token + security
# headers). Registered BEFORE the routes are imported so its before_request
# hook runs ahead of every view. Both spellings of the loopback host are
# accepted because either may appear in the Host header.
init_security(
    app,
    allowed_hosts={f'{SERVER_HOST}:{SERVER_PORT}', f'localhost:{SERVER_PORT}'},
)

# Importa le routes dopo aver creato app e aws_manager
from routes import *

def run_server():
    app.run(
        host=SERVER_HOST,
        port=SERVER_PORT,
        debug=False,  # With webview set False
        use_reloader=False
)

def create_application():
    server = threading.Thread(target=run_server)
    server.daemon = True
    server.start()

    # Wait a bit for the server to start
    time.sleep(1)

    # The session token is passed in the start URL: only this window knows it,
    # so only this window can load the page and call the API.
    webview.create_window(
        title='SSM Manager',
        url=f'http://{SERVER_HOST}:{SERVER_PORT}/?{TOKEN_QUERY_PARAM}={API_TOKEN}',
        width=1200,
        height=800,
        resizable=True
    )
    webview.start()

if __name__ == '__main__':
    create_application()
