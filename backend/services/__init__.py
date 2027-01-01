"""Service layer powering Flask route blueprints."""

from services.archive import (
    BatchArchiveResult,
    BatchArchiveStreamResult,
    build_batch_manifest,
    create_batch_archive,
    create_batch_archive_stream,
    make_manifest_item,
)
from services.cleanup import managed_spooled_file, managed_tempdir, safe_close
from services.conversion import (
    check_readiness,
    execute_merge_conversion,
    execute_single_conversion,
    map_conversion_exception,
)
from services.processing import (
    ConversionOptions,
    apply_pdf_postprocess,
    build_download_response,
    build_stream_download_response,
    parse_and_validate_upload,
    parse_bool_flag,
    parse_conversion_options,
    read_bounded_bytes,
    read_multi_uploads,
)

__all__ = [
    "BatchArchiveResult",
    "BatchArchiveStreamResult",
    "ConversionOptions",
    "apply_pdf_postprocess",
    "build_batch_manifest",
    "build_download_response",
    "build_stream_download_response",
    "check_readiness",
    "create_batch_archive",
    "create_batch_archive_stream",
    "execute_merge_conversion",
    "execute_single_conversion",
    "make_manifest_item",
    "managed_spooled_file",
    "managed_tempdir",
    "map_conversion_exception",
    "parse_and_validate_upload",
    "parse_bool_flag",
    "parse_conversion_options",
    "read_bounded_bytes",
    "read_multi_uploads",
    "safe_close",
]
