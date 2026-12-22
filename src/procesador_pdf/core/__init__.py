"""Núcleo de Procesador PDF: funciones puras sobre archivos, sin dependencia de la GUI.

Pensado para usarse igual desde la interfaz gráfica (V1) y desde scripts (V2).
Las páginas en parámetros de texto (``"1-3,5"``) son base 1; en listas de enteros son base 0.
"""
from .errors import PdfTallerError, PageRangeError, PasswordError, ProcesadorPdfError
from .organize import delete_pages, extract_pages, merge, page_count, reorder, rotate_pages, split
from .pages import parse_page_ranges, parse_range_groups
from .convert import IMAGE_EXTENSIONS, images_to_pdf
from .office import (EXCEL_EXTENSIONS, WORD_EXTENSIONS, ConversionReport, available_engines, excel_to_pdf,
                     find_libreoffice, office_to_pdf, pdf_to_excel, pdf_to_word, word_to_pdf)
from .edit import insert_images, insert_signature
from .text_edit import (AppliedEdit, TextEdit, TextEditReport, TextSegment, apply_text_edits, edit_text, list_text,
                        page_text, replace_text)
from .watermark import POSITIONS as WATERMARK_POSITIONS, apply_watermark, watermark
from .forms import FormField, fill_doc, fill_form, fill_from_csv, list_fields
from .optimize import (COMPRESS_LEVELS, OcrReport, RepairReport, SizeAnalysis, SizeReport, analyze, compress,
                       estimate_compression, find_tessdata, ocr, ocr_languages, repair)
from .integrity import VerifyResult, certificate_path, certify, file_hash, verify
from .security import (CompareResult, PageDiff, compare, find_text, find_text_labeled, generate_password,
                       is_encrypted, permissions, protect, redact, unlock)
from .placement import STAMP_SIZE, STAMP_SIZE_WITH_IMAGE, PageSpace, find_signature_area
from .signing import (DEFAULT_TSA, SignatureStatus, check_password_strength, create_certificate,
                      damaged_trusted_certificates,
                      export_public_certificate, sign, signer_certificate, signer_name, trust_certificate, trust_dir,
                      trusted_certificates, untrust_certificate, verify_signatures)

recognize_text = ocr  # nombre en lenguaje sencillo (la GUI dice «Reconocer texto»)

__all__ = [
    "list_text", "page_text", "edit_text", "replace_text", "apply_text_edits", "TextSegment", "TextEdit",
    "TextEditReport", "AppliedEdit",
    "watermark", "apply_watermark", "WATERMARK_POSITIONS",
    "list_fields", "fill_form", "fill_doc", "fill_from_csv", "FormField", "recognize_text",
    "ProcesadorPdfError", "PasswordError", "PageRangeError",
    "merge", "split", "extract_pages", "reorder", "delete_pages", "rotate_pages", "page_count",
    "parse_page_ranges", "parse_range_groups",
    "protect", "unlock", "is_encrypted", "generate_password", "permissions",
    "compare", "CompareResult", "PageDiff", "find_text", "find_text_labeled", "redact",
    "images_to_pdf", "IMAGE_EXTENSIONS",
    "pdf_to_word", "pdf_to_excel", "word_to_pdf", "excel_to_pdf", "office_to_pdf", "available_engines",
    "find_libreoffice", "ConversionReport", "WORD_EXTENSIONS", "EXCEL_EXTENSIONS", "insert_images", "insert_signature",
    "compress", "estimate_compression", "analyze", "repair", "ocr", "find_tessdata", "ocr_languages",
    "COMPRESS_LEVELS", "SizeReport", "SizeAnalysis", "RepairReport", "OcrReport",
    "find_signature_area", "PageSpace", "STAMP_SIZE", "STAMP_SIZE_WITH_IMAGE", "signer_name",
    "create_certificate", "check_password_strength", "sign", "verify_signatures", "SignatureStatus",
    "export_public_certificate", "trust_certificate", "untrust_certificate", "trusted_certificates",
    "trust_dir", "signer_certificate", "DEFAULT_TSA", "damaged_trusted_certificates",
    "file_hash", "certify", "verify", "certificate_path", "VerifyResult",
]
