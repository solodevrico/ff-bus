"""Restricted development operations for the FF Bus stdio adapter."""

import os
from pathlib import Path
import stat
import subprocess
import sys
from threading import Thread


PROJECT = Path(__file__).resolve().parent
TEST_TIMEOUT = 20
OUTPUT_LIMIT = 8192
FILE_LIMIT = 100
PROJECT_FILES = {
    'bus.py', 'dev_bridge.py', 'mcp_adapter.py', 'privacy_gateway.py',
    'README.txt', 'START_HERE.bat',
}


def _project_files():
    files = []
    truncated = False
    for path in PROJECT.iterdir():
        name = path.name
        if name not in PROJECT_FILES and not (
            name.startswith('test_') and path.suffix == '.py'
            and path.stem.isascii() and path.stem.isidentifier()
        ):
            continue
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError('Project source or test is not a regular project file.')
        if len(files) == FILE_LIMIT:
            truncated = True
        else:
            files.append(name)
    return {'files': sorted(files), 'truncated': truncated}


def _elevated():
    if os.name == 'nt':
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    return os.geteuid() == 0


def status():
    available = PROJECT.is_dir() and Path(sys.executable).is_file() and not _elevated()
    return {'available': available}


def run_tests():
    if not status()['available']:
        raise ValueError('Tests require an available, non-administrator Python session.')
    listing = _project_files()
    if listing['truncated']:
        raise ValueError('Too many project source and test files.')
    # Unittest discovery is limited to the flat project; do not recurse into packages.
    # Passing explicit modules also avoids importing a test package or linked directory.
    modules = [Path(name).stem for name in listing['files'] if name.startswith('test_')]
    if not modules:
        raise ValueError('No project tests found.')
    environment = {key: os.environ[key] for key in ('SYSTEMROOT', 'WINDIR')
                   if key in os.environ}
    command = [sys.executable, '-I', '-S', '-B', '-X', 'utf8', '-c',
               "import sys, unittest; sys.path.append('.'); unittest.main(module=None)",
               '-v', *modules]
    with subprocess.Popen(command, cwd=PROJECT, env=environment, shell=False,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, bufsize=0) as process:
        output = bytearray()
        overflow = False

        def collect():
            nonlocal overflow
            while chunk := process.stdout.read(4096):
                remaining = OUTPUT_LIMIT - len(output)
                output.extend(chunk[:remaining])
                overflow |= len(chunk) > remaining

        reader = Thread(target=collect, daemon=True)
        reader.start()
        timed_out = False
        try:
            process.wait(timeout=TEST_TIMEOUT)
        except subprocess.TimeoutExpired:
            timed_out = True
            process.kill()
            process.wait()
        reader.join(timeout=1)
        return {'passed': not timed_out and process.returncode == 0,
                'exit_code': process.returncode, 'timed_out': timed_out,
                'output': bytes(output).decode('utf-8', errors='replace'),
                'truncated': overflow or reader.is_alive()}


OPERATIONS = {
    'ff_dev_status': (status, 'Report whether the FF Bus development environment is available.'),
    'ff_list_files': (_project_files, 'List FF Bus project source, documentation and test files.'),
    'ff_run_tests': (run_tests, 'Run the fixed FF Bus Python unittest suite.'),
}
