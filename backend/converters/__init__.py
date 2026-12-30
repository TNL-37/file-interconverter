"""Public facade for the document and image conversion package."""

from converters.office import ConversionTimeoutError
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
    "convert_file",
    "get_formats_payload",
    "merge_files",
]
