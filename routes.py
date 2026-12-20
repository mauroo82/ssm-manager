from flask import jsonify, request, render_template
import urllib.request
import json as _json
import base64
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
from app import app, aws_manager, active_connections
from version import __version__
import subprocess
import random
import socket
import time
from subprocess import STARTUPINFO, STARTF_USESHOWWINDOW, CREATE_NEW_CONSOLE, SW_HIDE
import tempfile
import os
import re
import shutil
import logging
from preferences_handler import PreferencesHandler
import threading
import psutil
import webview
from validators import (
    LOG_LEVELS,
    PORT_MODES,
    TRANSFER_DIRECTIONS,
    ValidationError,
    sanitize_preferences_update,
    validate_choice,
    validate_instance_id,
    validate_local_dir,
    validate_local_file,
    validate_path_argument,
    validate_port,
    validate_profile,
    validate_region,
    validate_remote_host,
    validate_remote_user,
)
from dependencies import (
    MissingDependencyError,
    check_dependencies,
    require_session_tools,
)


# Create preferences handler instance
preferences_handler = PreferencesHandler()


@app.errorhandler(ValidationError)
def handle_validation_error(error: ValidationError):
    """Turn any ValidationError raised by a route into an HTTP 400 response.

    Validation runs at the top of each route, before its try/except block, so
    malformed input never reaches a subprocess and is reported to the UI with
    a clear message instead of a generic 500. The message never contains the
    rejected value (see validators.ValidationError).

    Args:
        error: The validation error raised by a validator.

    Returns:
        A ``(json, 400)`` Flask response.
    """
    logging.warning(f"Rejected request to {request.path}: {error}")
    return jsonify({'error': str(error)}), 400


@app.errorhandler(MissingDependencyError)
def handle_missing_dependency(error: MissingDependencyError):
    """Turn a missing AWS CLI / Session Manager Plugin into HTTP 424.

    424 (Failed Dependency) tells the UI that the request was fine but a
    required local tool is absent, so no process was started.

    Args:
        error: The error raised by dependencies.require_session_tools().

    Returns:
        A ``(json, 424)`` Flask response with a user-facing message.
    """
    logging.warning(f"Session not started for {request.path}: {error}")
    return jsonify({'error': str(error)}), 424


@app.route('/api/dependencies')
def get_dependencies():
    """Report whether the AWS CLI and Session Manager Plugin are installed.

    Called by the UI at startup to show a banner with links to the official
    AWS installation guides when a tool is missing.

    Returns:
        JSON from dependencies.check_dependencies(): ``all_ok`` and ``tools``.
    """
    return jsonify(check_dependencies(include_versions=True))


def _json_body() -> dict:
    """Return the request JSON body as a dict, or raise ValidationError.

    ``silent=True`` avoids Flask raising its own 400/415 HTML errors when the
    body is missing or not JSON; a non-object body is refused explicitly.

    Returns:
        The parsed JSON object.

    Raises:
        ValidationError: If the body is missing or not a JSON object.
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValidationError("Invalid request body")
    return data


def _validate_session_target(instance_id: str, data: dict) -> tuple:
    """Validate the instance ID, profile and region shared by all session routes.

    These three values are interpolated into the ``aws ssm start-session``
    command line, so each one must pass its allow-list check.

    Args:
        instance_id: Instance ID taken from the URL path.
        data: Parsed JSON body containing 'profile' and 'region'.

    Returns:
        Tuple ``(instance_id, profile, region)`` of validated values.

    Raises:
        ValidationError: If any of the three values is invalid.
    """
    return (
        validate_instance_id(instance_id),
        # Profile must also exist in the local AWS config (not just be well-formed).
        validate_profile(data.get('profile'), aws_manager.get_profiles()),
        validate_region(data.get('region')),
    )

active_connections = []

# Dict tracking in-progress file transfers: transfer_id -> state dict.
# Internal keys prefixed with '_' are not sent to the client.
active_transfers = {}

@app.route('/api/version')
def get_version():
    """Return the application version from version.py.

    Returns:
        JSON with key 'version' (str), e.g. {"version": "1.31"}.
    """
    return jsonify({'version': __version__})


@app.route('/api/profiles')
def get_profiles():
    """
    Endpoint to get available AWS profiles
    Returns: JSON list of profile names
    """
    try:
        logging.info("Attempting to load AWS profiles")
        profiles = aws_manager.get_profiles()
        return jsonify(profiles)
    except Exception as e:
        # Use proper logging instead of print
        logging.error(f"Failed to load AWS profiles: {str(e)}", exc_info=True)
        return jsonify({'error': 'Failed to load profiles'}), 500


@app.route('/api/refresh-profiles', methods=['POST'])
def refresh_profiles():
    """Refresh AWS profiles and maintain current connection if possible"""
    try:
        # Store current connection info
        current_profile = aws_manager.profile
        current_region = aws_manager.region
        
        # Get fresh list of profiles
        profiles = aws_manager.get_profiles()
        
        # Check if current profile is still valid
        is_current_valid = current_profile in profiles if current_profile else False
        
        response_data = {
            'status': 'success',
            'profiles': profiles,
            'currentProfile': current_profile if is_current_valid else None,
            'currentRegion': current_region if is_current_valid else None,
            'accountId': aws_manager.account_id if is_current_valid else None
        }
        
        logging.info(f"Profiles refreshed successfully. Found {len(profiles)} profiles")
        return jsonify(response_data)
        
    except Exception as e:
        logging.error(f"Failed to refresh profiles: {str(e)}")
        return jsonify({
            'status': 'error',
            'message': str(e)
        }), 500


@app.route('/api/regions')
def get_regions():
    try:
        regions = aws_manager.get_regions()
        return jsonify(regions)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/api/connect', methods=['POST'])
def connect():
    # Validate before creating any boto3 session (HTTP 400 on bad input).
    data = _json_body()
    profile = validate_profile(data.get('profile'), aws_manager.get_profiles())
    region = validate_region(data.get('region'))
    try:
        aws_manager.set_profile_and_region(profile, region)
        # Try to list instances immediately to verify connection
        instances = aws_manager.list_ssm_instances()
        
        # Include account ID in the response
        return jsonify({
            'status': 'success',
            'account_id': aws_manager.account_id
        })
        
        if isinstance(instances, dict) and 'error' in instances:
            # Token is expired
            return jsonify({'error': instances['error']}), 401
        return jsonify({'status': 'success'})
    except Exception as e:
        logging.error(f"Connection error: {str(e)}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/instances')
def get_instances():
    try:
        instances = aws_manager.list_ssm_instances()
        return jsonify(instances) if instances else jsonify([])
    except Exception as e:
        return jsonify({"error": str(e)}), 500



@app.route('/api/ssh/<instance_id>', methods=['POST'])
def start_ssh(instance_id):
    # All three values end up in a cmd.exe command line: validate them first.
    instance_id, profile, region = _validate_session_target(instance_id, _json_body())
    # Refuse early (HTTP 424) if aws / session-manager-plugin are missing.
    require_session_tools()
    try:
        # Crea un ID univoco per la connessione
        connection_id = f"ssh_{instance_id}_{int(time.time())}"
        
        # Crea il comando AWS SSM e avvia il processo
        cmd_command = f'aws ssm start-session --target {instance_id} --region {region} --profile {profile}'
        # /c closes cmd.exe automatically when aws ssm start-session exits,
        # so the connection is detected as terminated as soon as the SSH session ends.
        process = subprocess.Popen(f'start cmd /c "{cmd_command}"', shell=True)
        
        def find_cmd_pid():
            time.sleep(2)  # Wait for process to start
            for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
                try:
                    if proc.name().lower() == 'cmd.exe':
                        cmdline = ' '.join(proc.cmdline()).lower()
                        if cmd_command.lower() in cmdline:
                            return proc.pid
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            return None

        # Trova il PID del processo cmd.exe
        cmd_pid = find_cmd_pid()
        
        # Aggiungi alla lista delle connessioni attive
        connection = {
            'connection_id': connection_id,
            'instance_id': instance_id,
            'type': 'SSH',
            'process': process,
            'pid': cmd_pid
        }
        active_connections.append(connection)
        
        # Monitora il processo in un thread separato
        def monitor_process():
            try:
                if cmd_pid:
                    try:
                        proc = psutil.Process(cmd_pid)
                        proc.wait()  # Attendi che il processo termini
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                    finally:
                        # Rimuovi la connessione quando il processo termina
                        global active_connections
                        active_connections[:] = [c for c in active_connections 
                                              if c['connection_id'] != connection_id]
            except Exception as e:
                logging.error(f"Error monitoring SSH process: {str(e)}")
        
        thread = threading.Thread(target=monitor_process, daemon=True)
        thread.start()
        
        return jsonify({
            "status": "success",
            "connection_id": connection_id
        })
        
    except Exception as e:
        logging.error(f"Error starting SSH: {str(e)}")
        return jsonify({"error": str(e)}), 500



@app.route('/api/rdp/<instance_id>', methods=['POST'])
def start_rdp(instance_id):
    """Start an RDP session with improved monitoring"""
    # All three values end up in a PowerShell command line: validate them first.
    instance_id, profile, region = _validate_session_target(instance_id, _json_body())
    # Refuse early (HTTP 424) if aws / session-manager-plugin are missing.
    require_session_tools()
    try:
        # Generate connection ID
        connection_id = f"rdp_{instance_id}_{int(time.time())}"
        
        # Get free port
        local_port = find_free_port()
        if local_port is None:
            logging.error("Could not find available port for RDP connection")
            return jsonify({'error': 'No available ports for RDP connection'}), 503
        
        logging.info(f"Starting RDP - Instance: {instance_id}, Port: {local_port}")
        
        # Create AWS command
        aws_command = f"aws ssm start-session --target {instance_id} --document-name AWS-StartPortForwardingSession --parameters portNumber=3389,localPortNumber={local_port} --region {region} --profile {profile}"
        
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        
        # Start port forwarding process
        process = subprocess.Popen(
            ["powershell", "-Command", aws_command],
            startupinfo=startupinfo,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE
        )
        
        def find_powershell_pid():
            time.sleep(2)
            for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
                try:
                    if proc.name().lower() == 'powershell.exe':
                        cmdline = ' '.join(proc.cmdline()).lower()
                        if aws_command.lower() in cmdline:
                            return proc.pid
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
            return None
            
        # Find PowerShell process PID
        ps_pid = find_powershell_pid()
        
        # Start RDP client
        subprocess.Popen(f'mstsc /v:localhost:{local_port}')
        
        # Add to active connections
        connection = {
            'connection_id': connection_id,
            'instance_id': instance_id,
            'type': 'RDP',
            'local_port': local_port,
            'process': process,
            'pid': ps_pid
        }
        active_connections.append(connection)
        
        # Monitor process
        def monitor_process():
            try:
                if ps_pid:
                    try:
                        proc = psutil.Process(ps_pid)
                        proc.wait()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                    finally:
                        global active_connections
                        active_connections[:] = [c for c in active_connections 
                                              if c['connection_id'] != connection_id]
            except Exception as e:
                logging.error(f"Error monitoring RDP process: {str(e)}")
        
        thread = threading.Thread(target=monitor_process, daemon=True)
        thread.start()
        
        logging.info(f"RDP session started - Instance: {instance_id}, Port: {local_port}")
        return jsonify({
            "status": "success", 
            "connection_id": connection_id,
            "port": local_port
        })
        
    except Exception as e:
        logging.error(f"Error starting RDP: {str(e)}")
        return jsonify({"error": str(e)}), 500
    
    
    
@app.route('/api/instance-details/<instance_id>')
def get_instance_details(instance_id):
    """Get detailed information about a specific EC2 instance"""
    instance_id = validate_instance_id(instance_id)
    try:
        logging.info(f"Get instance details: {instance_id}")
        details = aws_manager.get_instance_details(instance_id)
        if details is None:
            return jsonify({'error': 'Instance details not found'}), 404
        return jsonify(details)
    except Exception as e:
        logging.error(f"Error getting instance details: {str(e)}")
        return jsonify({'error': str(e)}), 500
    
    
    
@app.route('/api/windows-password/<instance_id>', methods=['POST'])
def get_windows_password(instance_id: str):
    """Decrypt the Windows Administrator password for a Windows EC2 instance.

    Accepts a JSON body with 'private_key' (PEM text). Calls EC2 get_password_data,
    then decrypts the result locally using RSA PKCS1v15 — the private key never
    leaves the local machine.

    Args (JSON body):
        private_key (str): PEM-encoded RSA private key matching the instance key pair.

    Returns:
        JSON with 'password' (str) on success, or 'error' (str) on failure.
    """
    instance_id = validate_instance_id(instance_id)
    try:
        # get_json() without force=True: only application/json bodies are
        # accepted (force=True also parsed text/plain, i.e. cross-site forms).
        body = request.get_json(silent=True) or {}
        pem_text = (body.get('private_key') or '').strip()
        if not pem_text:
            return jsonify({'error': 'private_key is required'}), 400

        # Retrieve the encrypted password blob from AWS
        result = aws_manager.get_windows_password_data(instance_id)
        if 'error' in result:
            return jsonify({'error': result['error']}), 500

        password_data = result.get('password_data', '')
        if not password_data:
            return jsonify({'error': 'Password not yet available — instance may still be initialising'}), 404

        # Load the private key (supports RSA PEM with or without passphrase)
        try:
            private_key = serialization.load_pem_private_key(
                pem_text.encode('utf-8'),
                password=None,
            )
        except Exception as e:
            logging.warning(f"Failed to load private key: {e}")
            return jsonify({'error': f'Invalid private key: {e}'}), 400

        # Decrypt using PKCS1v15 (the scheme AWS uses for Windows password encryption)
        encrypted_bytes = base64.b64decode(password_data)
        plaintext = private_key.decrypt(encrypted_bytes, padding.PKCS1v15())
        password = plaintext.decode('utf-8')

        logging.info(f"Windows password decrypted successfully for instance {instance_id}")
        return jsonify({'password': password})

    except Exception as e:
        logging.error(f"Error decrypting Windows password for {instance_id}: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/preferences', methods=['GET'])
def get_preferences():
    """Get current preferences"""
    try:
        return jsonify(preferences_handler.preferences)
    except Exception as e:
        logging.error(f"Error getting preferences: {str(e)}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/preferences', methods=['POST'])
def update_preferences():
    """Update preferences"""
    # Only known keys with valid values are accepted (port range, log level...).
    new_preferences = sanitize_preferences_update(
        _json_body(),
        default_log_format=preferences_handler.DEFAULT_PREFERENCES['logging']['format'],
    )
    try:
        if preferences_handler.update_preferences(new_preferences):
            return jsonify({'status': 'success'})
        return jsonify({'error': 'Failed to update preferences'}), 500
    except Exception as e:
        logging.error(f"Error updating preferences: {str(e)}")
        return jsonify({'error': str(e)}), 500
    
    
@app.route('/api/refresh', methods=['POST'])
def refresh_data():
    """Refresh instances data"""
    try:
        instances = aws_manager.list_ssm_instances()
        return jsonify({
            "status": "success",
            "instances": instances if instances else []
        })
    except Exception as e:
        print(f"Error refreshing data: {str(e)}")
        return jsonify({"error": str(e)}), 500
    
    
@app.route('/api/custom-port/<instance_id>', methods=['POST'])
def start_custom_port(instance_id):
    """Start custom port forwarding with support for both local and remote host modes"""
    # Every value below is interpolated into a PowerShell command line.
    data = _json_body()
    instance_id, profile, region = _validate_session_target(instance_id, data)
    mode = validate_choice(data.get('mode', 'local'), PORT_MODES, "Mode")
    remote_port = validate_port(data.get('remote_port'), "Remote port")
    # Remote host is only used (and therefore only required) in 'other' mode.
    remote_host = (
        validate_remote_host(data.get('remote_host')) if mode == 'other' else None
    )
    # Refuse early (HTTP 424) if aws / session-manager-plugin are missing.
    require_session_tools()
    try:
        # Generate connection ID based on mode
        connection_id = f"port_{mode}_{instance_id}_{int(time.time())}"
        
        # Get free port
        local_port = find_free_port()
        if local_port is None:
            logging.error("Could not find available port for port forwarding")
            return jsonify({'error': 'No available ports'}), 503
            
        # Create appropriate AWS command based on mode
        if mode == 'local':
            logging.info(f"Starting local port forwarding - Instance: {instance_id}, Local: {local_port}, Remote: {remote_port}")
            aws_command = f"aws ssm start-session --target {instance_id} --document-name AWS-StartPortForwardingSession --parameters portNumber={remote_port},localPortNumber={local_port} --region {region} --profile {profile}"
        else:
            logging.info(f"Starting remote host port forwarding - Instance: {instance_id}, Host: {remote_host}, Port: {remote_port}")
            #aws_command = f'aws ssm start-session --region {region} --target {instance_id} --document-name AWS-StartPortForwardingSessionToRemoteHost --parameters host="{remote_host}",portNumber="{remote_port}",localPortNumber="{local_port}" --profile {profile}'
            aws_command = f"aws ssm start-session --target {instance_id} --document-name AWS-StartPortForwardingSessionToRemoteHost --parameters host={remote_host},portNumber={remote_port},localPortNumber={local_port} --region {region} --profile {profile}"
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        
        # Start port forwarding process
        process = subprocess.Popen(
            ["powershell", "-Command", aws_command],
            startupinfo=startupinfo,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE
        )
        
        # Define find_powershell_pid function
        def find_powershell_pid():
            time.sleep(2)
            for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
                try:
                    if proc.name().lower() == 'powershell.exe':
                        cmdline = ' '.join(proc.cmdline()).lower()
                        if aws_command.lower() in cmdline:
                            return proc.pid
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            return None
            
        # Find PowerShell process PID
        ps_pid = find_powershell_pid()
        
        # Create connection object with appropriate type and info
        connection = {
            'connection_id': connection_id,
            'instance_id': instance_id,
            'type': 'Remote Host Port' if mode != 'local' else 'Custom Port',
            'local_port': local_port,
            'remote_port': remote_port,
            'remote_host': remote_host if mode != 'local' else None,
            'process': process,
            'pid': ps_pid
        }
        active_connections.append(connection)
        
        # Monitor process
        def monitor_process():
            try:
                if ps_pid:
                    try:
                        proc = psutil.Process(ps_pid)
                        proc.wait()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                    finally:
                        global active_connections
                        active_connections[:] = [c for c in active_connections 
                                              if c['connection_id'] != connection_id]
            except Exception as e:
                logging.error(f"Error monitoring port forwarding process: {str(e)}")
        
        thread = threading.Thread(target=monitor_process, daemon=True)
        thread.start()
        
        response_data = {
            "status": "success",
            "connection_id": connection_id,
            "local_port": local_port,
            "remote_port": remote_port,
        }

        # Add remote_host to response only for remote mode
        if mode != 'local':
            response_data["remote_host"] = remote_host

        logging.info(f"Port forwarding started successfully - Mode: {mode}, Instance: {instance_id}")
        return jsonify(response_data)
        
    except Exception as e:
        logging.error(f"Error starting port forwarding: {str(e)}")
        return jsonify({"error": str(e)}), 500

@app.route('/api/active-connections')
def get_active_connections():
    """Get list of active connections with port information"""
    try:
        active = []
        to_remove = []
        
        for conn in active_connections:
            try:
                is_active = False
                pid = conn.get('pid')
                
                if pid:
                    try:
                        process = psutil.Process(pid)
                        if process.is_running():
                            # Per RDP e Custom Port, verifica anche che la porta sia ancora in uso
                            if conn['type'] in ['RDP', 'Custom Port']:
                                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                                try:
                                    result = sock.connect_ex(('127.0.0.1', conn['local_port']))
                                    is_active = (result == 0)  # La porta è in uso
                                finally:
                                    sock.close()
                            else:
                                is_active = True
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                        
                if is_active:
                    connection_info = {
                        'connection_id': conn['connection_id'],
                        'instance_id': conn['instance_id'],
                        'type': conn['type']
                    }
                    
                    # Add port information if available
                    if 'local_port' in conn:
                        connection_info['local_port'] = conn['local_port']
                    if 'remote_port' in conn:
                        connection_info['remote_port'] = conn['remote_port']
                        
                    active.append(connection_info)
                else:
                    to_remove.append(conn)
                    
            except Exception as e:
                logging.error(f"Error checking connection: {str(e)}")
                to_remove.append(conn)
                
        # Remove inactive connections
        for conn in to_remove:
            try:
                active_connections.remove(conn)
            except ValueError:
                pass
                
        return jsonify(active)
        
    except Exception as e:
        logging.error(f"Error getting active connections: {str(e)}")
        return jsonify([])
        


@app.route('/api/terminate-connection/<connection_id>', methods=['POST'])
def terminate_connection(connection_id):
    """Terminate a connection"""
    try:
        connection = next((c for c in active_connections 
                         if c.get('connection_id') == connection_id), None)
        
        if not connection:
            return jsonify({"error": "Connection not found"}), 404
            
        pid = connection.get('pid')
        if pid:
            try:
                process = psutil.Process(pid)
                # Termina il processo e tutti i suoi figli
                for child in process.children(recursive=True):
                    child.terminate()
                process.terminate()
                
                # Attendi che terminino
                gone, alive = psutil.wait_procs([process], timeout=3)
                for p in alive:
                    p.kill()
                    
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
                
        active_connections[:] = [c for c in active_connections 
                               if c.get('connection_id') != connection_id]
                               
        return jsonify({"status": "success"})
        
    except Exception as e:
        logging.error(f"Error terminating connection: {str(e)}")
        return jsonify({"error": str(e)}), 500


@app.route('/api/set-log-level', methods=['POST'])
def set_log_level():
    """Set the application logging level"""
    # Allow-list: getattr(logging, <anything>) would otherwise accept any
    # attribute name of the logging module.
    log_level = validate_choice(
        str(_json_body().get('logLevel', 'INFO')).upper(), LOG_LEVELS, "Log level"
    )
    try:

        # Convert string level to logging constant
        numeric_level = getattr(logging, log_level.upper())
        
        # Update root logger
        logging.getLogger().setLevel(numeric_level)
        
        # Update specific loggers if needed
        logging.getLogger('werkzeug').setLevel(numeric_level)
        
        return jsonify({'status': 'success'})
    except Exception as e:
        logging.error(f"Error setting log level: {str(e)}")
        return jsonify({'error': str(e)}), 500
    
    
# ---------------------------------------------------------------------------
# Update check
# ---------------------------------------------------------------------------

GITHUB_API_LATEST = "https://api.github.com/repos/mauroo82/ssm-manager/releases/latest"
GITHUB_RELEASES_PAGE = "https://github.com/mauroo82/ssm-manager/releases"


@app.route('/api/check-update', methods=['GET'])
def check_update():
    """Check GitHub for a newer release than the currently running version.

    Calls the GitHub Releases API (unauthenticated, 60 req/h limit — fine for
    a single-user desktop app). Compares the latest tag to __version__ using
    simple tuple comparison after stripping leading 'v' characters.

    Returns:
        JSON with:
            update_available (bool): True when a newer release exists on GitHub.
            current_version (str): The version currently running.
            latest_version (str): The latest tag found on GitHub.
            release_url (str): Direct link to the GitHub Releases page.
    """
    try:
        req = urllib.request.Request(
            GITHUB_API_LATEST,
            headers={"User-Agent": f"ssm-manager/{__version__}"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = _json.loads(resp.read().decode())

        latest_tag = data.get("tag_name", "").lstrip("v")
        current    = __version__.lstrip("v")

        def _to_tuple(v: str):
            """Convert version string to comparable int tuple, e.g. '2.1' → (2, 1)."""
            try:
                return tuple(int(x) for x in v.split("."))
            except ValueError:
                return (0,)

        update_available = _to_tuple(latest_tag) > _to_tuple(current)

        logging.info(
            f"Update check: current={current}, latest={latest_tag}, "
            f"update_available={update_available}"
        )
        return jsonify({
            "update_available": update_available,
            "current_version":  current,
            "latest_version":   latest_tag,
            "release_url":      GITHUB_RELEASES_PAGE,
        })

    except Exception as e:
        # Network errors are non-fatal — app works fine without update check
        logging.warning(f"Update check failed: {e}")
        return jsonify({
            "update_available": False,
            "current_version":  __version__,
            "latest_version":   None,
            "release_url":      GITHUB_RELEASES_PAGE,
            "error":            str(e),
        })


# ---------------------------------------------------------------------------
# File Transfer (SCP over SSM SSH tunnel)
# ---------------------------------------------------------------------------

@app.route('/api/check-scp')
def check_scp():
    """Check whether the 'scp' executable is available on this machine.

    Returns:
        JSON with key 'available' (bool).
    """
    available = shutil.which('scp') is not None
    return jsonify({'available': available})


@app.route('/api/file-dialog', methods=['POST'])
def open_file_dialog():
    """Open a native file or folder selection dialog via pywebview.

    Request body (JSON):
        type (str): 'open' for a single file, 'folder' for a directory.

    Returns:
        JSON with key 'path' (str or None if cancelled).
    """
    try:
        data = request.json or {}
        dialog_type_str = data.get('type', 'open')

        # webview.windows[0] is the single app window; create_file_dialog is
        # thread-safe in pywebview 6.x and blocks until the user selects.
        window = webview.windows[0]
        if dialog_type_str == 'folder':
            result = window.create_file_dialog(webview.FOLDER_DIALOG)
        else:
            result = window.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=False,
            )

        if result:
            return jsonify({'path': result[0]})
        return jsonify({'path': None})

    except Exception as e:
        logging.error(f"File dialog error: {e}")
        return jsonify({'path': None, 'error': str(e)})


@app.route('/api/transfer/<instance_id>', methods=['POST'])
def start_transfer(instance_id: str):
    """Start an SCP file transfer to/from an EC2 instance via an SSM SSH tunnel.

    Flow:
        1. Allocate a free local port and open an SSM port-forward to port 22.
        2. Wait up to 15 s for the tunnel port to become reachable.
        3. Run SCP against 127.0.0.1:<local_port>, capturing stdout/stderr for
           progress updates parsed via regex.
        4. Kill the tunnel once SCP exits.

    Request body (JSON):
        direction (str): 'upload' or 'download'.
        remote_user (str): SSH username on the remote instance (e.g. 'ec2-user').
        key_path (str): Optional path to an SSH private key (.pem).
        local_path (str): Local file path for upload source, or local destination
                          directory for download.
        remote_path (str): Remote destination directory for upload, or remote
                           source file path for download.
        profile (str): AWS CLI profile name.
        region (str): AWS region string.

    Returns:
        JSON with 'transfer_id' on success.
    """
    # --- Validate everything before starting the tunnel or scp ---
    data = _json_body()
    instance_id, profile, region = _validate_session_target(instance_id, data)
    direction = validate_choice(
        (data.get('direction') or '').strip(), TRANSFER_DIRECTIONS, "Direction"
    )
    remote_user = validate_remote_user((data.get('remote_user') or 'ec2-user').strip())
    remote_path = validate_path_argument(
        (data.get('remote_path') or '').strip(), "Remote path"
    )
    # Local side: upload needs an existing file, download an existing folder.
    raw_local = (data.get('local_path') or '').strip()
    local_path = (
        validate_local_file(raw_local, "Local file")
        if direction == 'upload'
        else validate_local_dir(raw_local, "Local destination folder")
    )
    # Key is optional (ssh-agent / ~/.ssh); when given it must be a real file.
    raw_key = (data.get('key_path') or '').strip()
    key_path = validate_local_file(raw_key, "SSH key") if raw_key else ''
    # The SSH tunnel is an SSM port-forward: needs aws + session-manager-plugin.
    require_session_tools()
    try:
        transfer_id = f"transfer_{instance_id}_{int(time.time())}"
        filename = os.path.basename(
            local_path if direction == 'upload' else remote_path
        )

        active_transfers[transfer_id] = {
            'progress': 0,
            'status': 'starting',
            'message': 'Setting up SSH tunnel…',
            'filename': filename,
            'speed': '',
            'eta': '',
            '_tunnel_process': None,  # not sent to client
            '_cancelled': False,      # set by DELETE /api/transfer/<id>
        }

        def run_transfer():
            """Background thread: tunnel → SCP → cleanup."""
            tunnel_proc = None
            try:
                # --- Step 1: start SSM port-forward to port 22 ---
                local_port = find_free_port()
                if not local_port:
                    active_transfers[transfer_id].update({
                        'status': 'error',
                        'message': 'No free port available for SSH tunnel.',
                    })
                    return

                aws_cmd = (
                    f"aws ssm start-session --target {instance_id} "
                    f"--document-name AWS-StartPortForwardingSession "
                    f"--parameters portNumber=22,localPortNumber={local_port} "
                    f"--region {region} --profile {profile}"
                )
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = subprocess.SW_HIDE

                tunnel_proc = subprocess.Popen(
                    ["powershell", "-Command", aws_cmd],
                    startupinfo=startupinfo,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                active_transfers[transfer_id]['_tunnel_process'] = tunnel_proc

                # --- Step 2: wait for the tunnel port to become reachable ---
                active_transfers[transfer_id]['message'] = 'Waiting for SSH tunnel…'
                tunnel_ready = False
                for _ in range(15):
                    if active_transfers[transfer_id].get('_cancelled'):
                        return
                    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    try:
                        if s.connect_ex(('127.0.0.1', local_port)) == 0:
                            tunnel_ready = True
                            break
                    finally:
                        s.close()
                    time.sleep(1)

                if not tunnel_ready:
                    active_transfers[transfer_id].update({
                        'status': 'error',
                        'message': 'SSH tunnel did not become ready. Check SSM connectivity and that SSH (port 22) is open on the instance.',
                    })
                    return

                if active_transfers[transfer_id].get('_cancelled'):
                    return

                # --- Step 3: build SCP command ---
                scp_cmd = [
                    'scp',
                    '-P', str(local_port),
                    '-o', 'StrictHostKeyChecking=no',
                    '-o', 'UserKnownHostsFile=/dev/null',
                ]
                if key_path:
                    scp_cmd += ['-i', key_path]

                # '--' ends option parsing: nothing after it can be read as an
                # scp option (defence in depth on top of the validators).
                scp_cmd.append('--')

                if direction == 'upload':
                    scp_cmd += [local_path, f'{remote_user}@127.0.0.1:{remote_path}']
                else:
                    scp_cmd += [f'{remote_user}@127.0.0.1:{remote_path}', local_path]

                active_transfers[transfer_id].update({
                    'status': 'running',
                    'message': 'Transferring…',
                    'progress': 0,
                })

                # --- Step 4: run SCP, parse progress from merged stdout+stderr ---
                scp_proc = subprocess.Popen(
                    scp_cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,  # merge stderr so we capture progress
                    startupinfo=startupinfo,
                    encoding='utf-8',
                    errors='replace',
                )

                # SCP writes progress using \r to overwrite the same terminal line.
                # When piped, each \r-terminated chunk is a progress update.
                buf = ''
                while True:
                    if active_transfers[transfer_id].get('_cancelled'):
                        scp_proc.terminate()
                        return
                    chunk = scp_proc.stdout.read(256)
                    if not chunk:
                        break
                    buf += chunk
                    # Split on both \r and \n to capture each progress line
                    parts = re.split(r'[\r\n]', buf)
                    buf = parts[-1]  # keep partial last line for next iteration
                    for line in parts[:-1]:
                        line = line.strip()
                        if not line:
                            continue
                        # SCP progress format: "filename  45%  512KB  1.0MB/s  0:01 ETA"
                        m = re.search(
                            r'(\d+)%\s+([\d.]+\s*\S+)\s+([\d.]+\s*\S+/s)\s*([\d:]+)?\s*(ETA)?',
                            line
                        )
                        if m:
                            pct   = int(m.group(1))
                            speed = (m.group(3) or '').strip()
                            eta   = (m.group(4) or '').strip()
                            active_transfers[transfer_id].update({
                                'progress': pct,
                                'speed': speed,
                                'eta': eta,
                                'message': f'Transferring… {pct}%',
                            })

                scp_proc.wait()

                if active_transfers[transfer_id].get('_cancelled'):
                    return

                if scp_proc.returncode == 0:
                    active_transfers[transfer_id].update({
                        'status': 'completed',
                        'progress': 100,
                        'message': 'Transfer completed successfully!',
                        'speed': '',
                        'eta': '',
                    })
                else:
                    active_transfers[transfer_id].update({
                        'status': 'error',
                        'message': (
                            f'SCP exited with code {scp_proc.returncode}. '
                            'Check SSH key, username, and remote path.'
                        ),
                    })

            except Exception as exc:
                logging.error(f"File transfer error [{transfer_id}]: {exc}")
                active_transfers[transfer_id].update({
                    'status': 'error',
                    'message': str(exc),
                })
            finally:
                if tunnel_proc:
                    try:
                        tunnel_proc.terminate()
                    except Exception:
                        pass
                if transfer_id in active_transfers:
                    active_transfers[transfer_id]['_tunnel_process'] = None

        threading.Thread(target=run_transfer, daemon=True).start()
        return jsonify({'status': 'success', 'transfer_id': transfer_id})

    except Exception as e:
        logging.error(f"Error starting transfer: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/transfer-progress/<transfer_id>')
def get_transfer_progress(transfer_id: str):
    """Return the current progress of a file transfer.

    Returns:
        JSON with progress (int 0-100), status, message, filename, speed, eta.
    """
    t = active_transfers.get(transfer_id)
    if not t:
        return jsonify({'error': 'Transfer not found'}), 404
    return jsonify({
        'progress': t['progress'],
        'status':   t['status'],
        'message':  t['message'],
        'filename': t.get('filename', ''),
        'speed':    t.get('speed', ''),
        'eta':      t.get('eta', ''),
    })


@app.route('/api/transfer/<transfer_id>', methods=['DELETE'])
def cancel_transfer(transfer_id: str):
    """Cancel an in-progress file transfer.

    Sets the _cancelled flag (checked by the background thread) and terminates
    the SSM tunnel process immediately.
    """
    t = active_transfers.get(transfer_id)
    if t:
        t['_cancelled'] = True
        t['status']  = 'cancelled'
        t['message'] = 'Transfer cancelled.'
        proc = t.get('_tunnel_process')
        if proc:
            try:
                proc.terminate()
            except Exception:
                pass
    return jsonify({'status': 'success'})


# ---------------------------------------------------------------------------
# Utility functions
# ---------------------------------------------------------------------------

# Update this function in routes.py
def find_free_port():
    """Find a free port using the configured range"""
    # Get preferences from frontend
    start_port, end_port = preferences_handler.get_port_range()
    logging.debug(f"Finding free port between {start_port} and {end_port}")
    start = start_port
    end = end_port
    max_attempts = 20
    """
    Find a free port in the given range for AWS SSM port forwarding
    Safe implementation for Windows systems
    
    Args:
        start (int): Start of port range (default: 60000)
        end (int): End of port range (default: 60100)
        max_attempts (int): Maximum number of attempts to find a port
    
    Returns:
        int: A free port number or None if no port is found
    """
    logging.debug(f"Searching for free port between {start} and {end}")
    
    used_ports = set()
    for _ in range(max_attempts):
        port = random.randint(start, end)
        
        if port in used_ports:
            continue
            
        used_ports.add(port)
        
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            # Just try to connect to the port
            # If connection fails, port is likely free
            result = sock.connect_ex(('127.0.0.1', port))
            sock.close()
            
            if result != 0:  # Port is available
                logging.info(f"Found free port: {port}")
                return port
            else:
                logging.debug(f"Port {port} is in use")
                
        except Exception as e:
            logging.debug(f"Error checking port {port}: {str(e)}")
        finally:
            sock.close()
    
    logging.error(f"No free port found after {max_attempts} attempts")
    return None

# Add route for serving the main page
@app.route('/')
def home():
    return render_template('index.html')