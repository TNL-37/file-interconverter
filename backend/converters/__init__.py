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
    parse_page_range,
    select_pdf_pages,
    validate_conversion_mode,
    image_quality,
    validate_image_quality,
    ocr_language,
    image_max_dim,
    validate_max_dim,
    validate_ocr_lang,
    validate_pdf_rotation,
    validate_page_range_syntax,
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
    "parse_page_range",
    "select_pdf_pages",
    "validate_conversion_mode",
    "image_quality",
    "validate_image_quality",
    "ocr_language",
    "image_max_dim",
    "validate_max_dim",
    "validate_ocr_lang",
    "validate_pdf_rotation",
    "validate_page_range_syntax",
]
