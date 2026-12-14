"""Compatibility import for the shared attachment processing service."""

import sys

from app.services import attachment_processing

sys.modules[__name__] = attachment_processing
