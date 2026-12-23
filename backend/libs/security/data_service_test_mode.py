"""Temporary, narrowly scoped anonymous data-service testing switch.

Enable by writing `enabled` to output/data-services-noauth.enabled in the API
working directory. Remove the file to restore authentication without restart.
The switch turns itself off 24 hours after the file was written: it once stayed on
in production from 09-29 to 12-22 because nobody remembered it, and anonymous OCR
uploads are billed per page. Rewrite the file to extend a test by another day.
Anonymous OCR jobs use a shared test identity; existing users' jobs remain private.
"""
import re
import time
from pathlib import Path

ACTOR = 'internal-data-services-test'
SWITCH = 'output/data-services-noauth.enabled'
MAX_AGE_SECONDS = 24 * 3600

def enabled():
    try:
        switch = Path(SWITCH)
        if time.time() - switch.stat().st_mtime > MAX_AGE_SECONDS:
            return False
        return switch.read_text().strip() == 'enabled'
    except OSError:
        return False

def allows(method, path):
    if not enabled():
        return False
    if path.startswith('/api/'):
        path = path[4:]
    if path == '/mcp/data-services' and method in {'POST', 'GET', 'DELETE'}:
        return True
    if method == 'PUT' and re.fullmatch(r'/mcp/data-services/uploads/[A-Za-z0-9_.-]{1,2048}', path):
        return True
    if method == 'GET':
        return path in {'/inspection-services/capabilities', '/inspection-services/standards'} or bool(
            re.fullmatch(r'/inspection-services/standards/[A-Za-z0-9_-]+/canonical', path)
            or re.fullmatch(r'/internal/ocr/mineru/tasks/[A-Za-z0-9_-]+(?:/result)?', path))
    return method == 'POST' and path in {
        '/inspection-services/standard-status', '/inspection-services/certificate-validity',
        '/inspection-services/certificate-registry', '/internal/ocr/mineru/tasks/upload'}
