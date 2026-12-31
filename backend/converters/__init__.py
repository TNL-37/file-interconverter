"""Public facade for the document and image conversion package."""

from converters.office import (
    ConversionTimeoutError,
    ServiceBusyError,
    acquire_libreoffice_slot,
    check_deadline,
    conversion_deadline,
)
from converters.options import (
    SUPPORTED_MODES,
    conversion_mode,
    validate_conversion_mode,
)
from converters.registry import (
    CONVERTER_REGISTRY,
    DISPATCH_TABLE,
    ConverterSpec,
    convert_file,
    get_formats_payload,
    merge_files,
)

__all__ = [
    "CONVERTER_REGISTRY",
    "DISPATCH_TABLE",
    "ConversionTimeoutError",
    "ConverterSpec",
    "SUPPORTED_MODES",
    "ServiceBusyError",
    "acquire_libreoffice_slot",
    "check_deadline",
    "conversion_deadline",
    "conversion_mode",
    "convert_file",
    "get_formats_payload",
    "merge_files",
    "validate_conversion_mode",
]
