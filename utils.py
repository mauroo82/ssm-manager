import subprocess
import psutil
import logging
import time

logger = logging.getLogger(__name__)

def kill_process_tree(pid):
    """Kill a process and all its children"""
    try:
        parent = psutil.Process(pid)
        children = parent.children(recursive=True)
        
        for child in children:
            try:
                child.terminate()
                child.wait(timeout=5)
            except (psutil.NoSuchProcess, psutil.TimeoutExpired):
                child.kill() if child.is_running() else None
        
        parent.terminate()
        try:
            parent.wait(timeout=5)
        except psutil.TimeoutExpired:
            parent.kill()
            
        return True
    except psutil.NoSuchProcess:
        logger.warning(f"Process {pid} no longer exists")
        return False
    except Exception as e:
        logger.error(f"Error killing process tree: {str(e)}")
        return False

# NOTE: check_aws_dependencies() was removed. It was never called, and its
# plugin check ("aws ssm start-session --version") only printed the AWS CLI
# version, so a missing Session Manager Plugin went undetected. The working
# implementation lives in dependencies.py (used at startup and before every
# session).

def monitor_connections(connections):
    """Monitor active connections and remove dead ones"""
    dead_connections = []
    for conn in connections:
        if conn['process'].poll() is not None:
            dead_connections.append(conn)
    
    for conn in dead_connections:
        connections.remove(conn)
    
    return len(dead_connections)