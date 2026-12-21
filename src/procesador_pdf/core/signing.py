"""Firma digital con certificado (PAdES) y su verificación, usando pyHanko.

A diferencia de pegar una imagen, la firma digital sella criptográficamente el documento:
cualquier cambio posterior se detecta al verificarla (en Procesador PDF, Adobe Reader, etc.).

Medidas de seguridad (v0.4):

- Llave RSA de 3072 bits, resumen SHA-256 y formato PAdES.
- Contraseña robusta obligatoria para los certificados nuevos (protege la llave privada).
- Sello de tiempo opcional de un tercero (RFC 3161): prueba la fecha aunque el reloj del PC mienta.
- Lista de certificados de confianza: compare la huella SHA-256 con el firmante una vez y
  desde entonces sus firmas se ven como verificadas (y las de un impostor, no).
- Autoverificación: tras firmar se valida el resultado antes de guardarlo.
- Bloqueo (certificación DocMDP): cualquier cambio posterior se informa como violación.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import logging
import os
from dataclasses import dataclass, field as dc_field
from pathlib import Path

from ._io import PathLike
from .errors import PasswordError, ProcesadorPdfError
from .placement import STAMP_SIZE, STAMP_SIZE_WITH_IMAGE, PageSpace

DEFAULT_TSA = "https://timestamp.digicert.com"

log = logging.getLogger(__name__)


# ---------------------------------------------------------------- certificados

def check_password_strength(password: str) -> None:
    """La llave privada del certificado se protege con esta contraseña: se exige que sea robusta."""
    problems = []
    if len(password) < 8:
        problems.append("tener al menos 8 caracteres")
    kinds = sum([any(c.islower() for c in password), any(c.isupper() for c in password),
                 any(c.isdigit() for c in password), any(not c.isalnum() for c in password)])
    if kinds < 3:
        problems.append("combinar al menos 3 de: minúsculas, mayúsculas, números y símbolos")
    if problems:
        raise ProcesadorPdfError("Contraseña del certificado débil: debe " + " y ".join(problems) + ".")


def create_certificate(output: PathLike, name: str, password: str, *, email: str | None = None,
                       organization: str | None = None, days: int = 1825) -> Path:
    """Crea un certificado personal autofirmado (.p12) para firmar documentos.

    Sirve para firmas internas (equipo, universidad). Para validez legal se usa un certificado
    emitido por una entidad certificadora; ``sign`` acepta ambos.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    if not name.strip():
        raise ProcesadorPdfError("Indique el nombre del firmante")
    check_password_strength(password)
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    attrs = [x509.NameAttribute(NameOID.COMMON_NAME, name.strip())]
    if organization:
        attrs.append(x509.NameAttribute(NameOID.ORGANIZATION_NAME, organization))
    if email:
        attrs.append(x509.NameAttribute(NameOID.EMAIL_ADDRESS, email))
    subject = x509.Name(attrs)
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject).issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=True, key_encipherment=False,
                                     data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                     crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.EMAIL_PROTECTION]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    data = pkcs12.serialize_key_and_certificates(
        name.encode(), key, cert, None, serialization.BestAvailableEncryption(password.encode()))
    out = Path(output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return out


def _fingerprint(der: bytes) -> str:
    h = hashlib.sha256(der).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def _load_x509(data: bytes):
    from cryptography import x509
    try:
        return x509.load_der_x509_certificate(data)
    except ValueError:
        return x509.load_pem_x509_certificate(data)


def export_public_certificate(p12: PathLike, password: str, output: PathLike) -> tuple[Path, str]:
    """Exporta el certificado PÚBLICO de un .p12 a un .cer (sin la llave privada) para compartirlo.

    Quien lo reciba puede marcarlo como de confianza y así sus firmas se verán como verificadas.
    Devuelve ``(ruta, huella_sha256)``.
    """
    from cryptography.hazmat.primitives.serialization import Encoding, pkcs12
    try:
        _, cert, _ = pkcs12.load_key_and_certificates(Path(p12).read_bytes(),
                                                      password.encode() if password else None)
    except Exception as exc:
        raise PasswordError(f"No se pudo abrir el certificado: {exc}") from exc
    if cert is None:
        raise ProcesadorPdfError("El archivo no contiene un certificado")
    der = cert.public_bytes(Encoding.DER)
    out = Path(output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(der)
    return out, _fingerprint(der)


# ---------------------------------------------------------------- lista de confianza

def trust_dir() -> Path:
    """Carpeta con los certificados públicos que el usuario marcó como de confianza.

    Windows: ``%APPDATA%\\ProcesadorPDF\\confianza``. Se puede cambiar con ``PROCESADOR_PDF_TRUST_DIR``.
    """
    base = os.environ.get("PROCESADOR_PDF_TRUST_DIR")
    if base:
        d = Path(base)
    elif os.name == "nt":
        d = Path(os.environ.get("APPDATA", str(Path.home()))) / "ProcesadorPDF" / "confianza"
    else:
        d = Path.home() / ".config" / "procesador_pdf" / "confianza"
    d.mkdir(parents=True, exist_ok=True)
    return d


def trusted_certificates() -> list[Path]:
    return sorted(p for p in trust_dir().glob("*") if p.suffix.lower() in (".cer", ".crt", ".pem", ".der"))


def damaged_trusted_certificates() -> list[tuple[Path, str]]:
    """Archivos de la carpeta de confianza que no se pueden leer como certificado: ``(ruta, motivo)``."""
    bad = []
    for p in trusted_certificates():
        try:
            _load_x509(p.read_bytes())
        except Exception as exc:
            bad.append((p, _reason(exc)))
    return bad


def _reason(exc: Exception) -> str:
    return str(exc).strip() or type(exc).__name__


def _report_damaged(path: Path, exc: Exception) -> str:
    reason = _reason(exc)
    log.warning("Certificado de confianza dañado o ilegible, se ignora: %s (%s)", path, reason)
    return f"{path.name} ({reason})"


def trust_certificate(cert: PathLike | bytes, name: str | None = None) -> Path:
    """Agrega un certificado público (.cer/.pem o bytes DER) a la lista de confianza."""
    from cryptography.hazmat.primitives.serialization import Encoding
    c = _load_x509(cert if isinstance(cert, bytes) else Path(cert).read_bytes())
    der = c.public_bytes(Encoding.DER)
    fp = _fingerprint(der).replace(":", "")[:16]
    label = name or c.subject.rfc4514_string()
    safe = "".join(ch for ch in label if ch.isalnum() or ch in " -_")[:40].strip()
    out = trust_dir() / f"{safe or 'certificado'}_{fp}.cer"
    out.write_bytes(der)
    return out


def untrust_certificate(fingerprint: str) -> bool:
    """Quita de la lista de confianza el certificado con esa huella SHA-256."""
    from cryptography.hazmat.primitives.serialization import Encoding
    target = fingerprint.replace(":", "").upper()
    for p in trusted_certificates():
        try:
            der = _load_x509(p.read_bytes()).public_bytes(Encoding.DER)
        except Exception as exc:
            _report_damaged(p, exc)
            continue
        if _fingerprint(der).replace(":", "") == target:
            p.unlink()
            return True
    return False


# ---------------------------------------------------------------- firmar

def _load_signer(p12: PathLike, password: str):
    from pyhanko.sign import signers
    try:
        signer = signers.SimpleSigner.load_pkcs12(str(p12), passphrase=password.encode() if password else None)
    except Exception as exc:
        raise PasswordError(f"No se pudo abrir el certificado: {exc}") from exc
    if signer is None:
        raise PasswordError("Contraseña del certificado incorrecta")
    na = signer.signing_cert["tbs_certificate"]["validity"]["not_after"].native
    if na < dt.datetime.now(dt.timezone.utc):
        raise ProcesadorPdfError(f"El certificado venció el {na.date().isoformat()}: no se puede firmar con él")
    return signer


def signer_name(p12: PathLike, password: str) -> str:
    """Nombre del titular del certificado. Falla si la contraseña es incorrecta o el certificado venció."""
    return _load_signer(p12, password).subject_name


def _stamp_style(text: str, rotation: int):
    """Estilo del sello; en una página girada lo gira al revés para que se lea derecho."""
    from pyhanko.pdf_utils import generic
    from pyhanko.pdf_utils.layout import BoxConstraints
    from pyhanko.stamp import TextStamp, TextStampStyle

    if not rotation:
        return TextStampStyle(stamp_text=text)
    matrix = {90: (0, 1, -1, 0, 0, 0), 180: (-1, 0, 0, -1, 0, 0), 270: (0, -1, 1, 0, 0, 0)}[rotation]

    class RotatedStamp(TextStamp):
        def as_form_xobject(self):
            form = super().as_form_xobject()
            form[generic.pdf_name("/Matrix")] = generic.ArrayObject(generic.NumberObject(v) for v in matrix)
            return form

    class RotatedStyle(TextStampStyle):
        def create_stamp(self, writer, box, text_params):
            if rotation != 180:
                box = BoxConstraints(width=box.height, height=box.width)
            return RotatedStamp(writer=writer, style=self, box=box, text_params=text_params)

    return RotatedStyle(stamp_text=text)


def _add_signature_page(doc, name: str, reason: str, location: str, size: tuple[float, float]) -> tuple:
    """Agrega al final una hoja para la firma, del tamaño de la última. Devuelve el recuadro del sello."""
    import pymupdf
    count = doc.page_count
    last = doc[-1].rect
    # En páginas muy pequeñas (tiquetes, tarjetas) el sello no cabría: se usa tamaño carta.
    w, h = (last.width, last.height) if min(last.width, last.height) >= 360 else (612, 792)
    page = doc.new_page(width=w, height=h)
    x = 60
    page.insert_text((x, 80), "Hoja de firma", fontname="hebo", fontsize=18)
    lines = [f"Documento: {name}",
             "La firma de esta hoja cubre todo el documento: "
             f"{'la página anterior' if count == 1 else f'las {count} páginas anteriores'}."]
    lines += [f"{label}: {value}" for label, value in (("Motivo", reason), ("Lugar", location)) if value]
    y = 100
    for line in lines:
        # insert_textbox no escribe nada si el texto no cabe: se le da más alto hasta que quepa.
        for height in (18, 32, 46, 74, 116):
            left = page.insert_textbox((x, y, w - x, y + height), line, fontname="helv", fontsize=10)
            if left >= 0:
                y += height
                break
    y += 14
    return x, y, x + size[0], y + size[1]


def sign(
    input: PathLike,
    output: PathLike,
    p12: PathLike,
    p12_password: str,
    *,
    reason: str = "",
    location: str = "",
    contact: str = "",
    page: int | None = None,
    rect: tuple[float, float, float, float] | None = None,
    lock: bool = True,
    signature_image: PathLike | None = None,
    timestamp_url: str | None = None,
    timestamper=None,
    new_page: bool = False,
    document_name: str | None = None,
) -> Path:
    """Firma digitalmente el PDF con el certificado ``p12`` (PAdES, SHA-256).

    - ``page``/``rect`` (base 0, coordenadas PyMuPDF): recuadro visible con el nombre y la fecha.
      Con ``page`` y sin ``rect`` se busca un espacio libre en esa página para no tapar contenido.
      Sin ninguno la firma es invisible (se ve en el panel de firmas del lector).
    - ``new_page=True``: agrega una hoja al final con los datos de la firma y pone allí el sello.
      ``document_name`` es el nombre que aparece en esa hoja (por defecto, el del archivo).
    - ``signature_image``: imagen de la firma manuscrita, se dibuja en la parte superior del recuadro.
    - ``lock=True`` certifica el documento sin permitir cambios posteriores (DocMDP).
    - ``timestamp_url``: servidor de sellado de tiempo RFC 3161 (p. ej. :data:`DEFAULT_TSA`).
      Necesita internet. ``timestamper``: objeto de pyHanko ya configurado (alternativa avanzada).

    Tras firmar se verifica el resultado; si no fuera válido no se escribe ``output``.
    La firma debe ser el último paso: cualquier edición posterior la invalida.
    """
    import pymupdf
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import fields, signers

    if new_page and (page is not None or rect is not None):
        raise ProcesadorPdfError("Elija una sola opción: firmar en una página o en una hoja adicional")
    src = Path(input)
    data = src.read_bytes()
    with pymupdf.open(stream=data, filetype="pdf") as d:
        if d.needs_pass or d.metadata.get("encryption"):
            raise ProcesadorPdfError("Quite la protección con contraseña antes de firmar. "
                                 "La firma digital debe ser el último paso.")
        if page is not None and not 0 <= page < d.page_count:
            raise ProcesadorPdfError(f"La página {page + 1} no existe")
        size = STAMP_SIZE_WITH_IMAGE if signature_image else STAMP_SIZE
        already_signed = d.get_sigflags() > 0
        changed = False
        if new_page:
            if already_signed:
                raise ProcesadorPdfError("El documento ya tiene firmas: agregar una hoja las invalidaría. "
                                     "Firme en una de sus páginas.")
            rect = _add_signature_page(d, document_name or src.name, reason, location, size)
            page = d.page_count - 1
            changed = True
        elif page is not None and rect is None:
            rect = PageSpace(d[page]).find_stamp(size)
            if rect is None:
                raise ProcesadorPdfError(f"La página {page + 1} no tiene espacio libre para el sello de la firma. "
                                     "Elija otra página, indique el lugar o firme en una hoja adicional.")
            rect = tuple(pymupdf.Rect(rect) * d[page].derotation_matrix)
        visible = page is not None and rect is not None
        box = rotation = None
        if visible:
            pg = d[page]
            rotation = pg.rotation
            shown = pymupdf.Rect(rect) * pg.rotation_matrix       # como se ve en pantalla
            if signature_image:
                if already_signed:
                    raise ProcesadorPdfError("El documento ya tiene firmas: no se puede agregar la imagen sin "
                                         "invalidarlas. Firme sin imagen manuscrita.")
                mid = shown.y0 + shown.height * 0.5
                pg.insert_image(pymupdf.Rect(shown.x0, shown.y0, shown.x1, mid) * pg.derotation_matrix,
                                filename=str(signature_image), keep_proportion=True, rotate=rotation)
                shown.y0 = mid
                changed = True
            r = shown * pg.derotation_matrix * pg.transformation_matrix     # PDF: origen abajo a la izquierda
            box = tuple(round(v) for v in r)
        if changed:
            data = d.tobytes(garbage=3, deflate=True)
    signer = _load_signer(p12, p12_password)
    field_name = f"Firma_{dt.datetime.now():%Y%m%d_%H%M%S}"
    if timestamper is None and timestamp_url:
        from pyhanko.sign.timestamps import HTTPTimeStamper
        timestamper = HTTPTimeStamper(timestamp_url, timeout=20)
    meta = signers.PdfSignatureMetadata(
        field_name=field_name, reason=reason or None, location=location or None,
        contact_info=contact or None, md_algorithm="sha256",
        certify=lock, docmdp_permissions=fields.MDPPerm.NO_CHANGES if lock else fields.MDPPerm.FILL_FORMS,
        subfilter=fields.SigSeedSubFilter.PADES,
    )
    w = IncrementalPdfFileWriter(io.BytesIO(data), strict=False)
    style = None
    if visible:
        fields.append_signature_field(w, fields.SigFieldSpec(field_name, on_page=page, box=box))
        style = _stamp_style("Firmado digitalmente por:\n%(signer)s\n%(ts)s", rotation)
    pdf_signer = signers.PdfSigner(meta, signer=signer, stamp_style=style, timestamper=timestamper)
    buf = io.BytesIO()
    try:
        pdf_signer.sign_pdf(w, output=buf)
    except Exception as exc:
        if timestamper is not None and "time" in f"{type(exc).__name__} {exc}".lower():
            raise ProcesadorPdfError(f"No se pudo obtener el sello de tiempo de {timestamp_url or 'el servidor'}: "
                                 f"{exc}\nRevise la conexión a internet o firme sin sello de tiempo.") from exc
        raise ProcesadorPdfError(f"No se pudo firmar: {exc}") from exc
    out = Path(output)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_bytes(buf.getvalue())
    try:
        st = verify_signatures(tmp)
        if not st or not (st[-1].intact and st[-1].covers_all):
            raise ProcesadorPdfError("La verificación de la firma recién creada falló; no se guardó el archivo")
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return out


# ---------------------------------------------------------------- verificar

@dataclass
class SignatureStatus:
    field: str
    signer: str
    signed_at: str
    intact: bool           # el contenido firmado no cambió
    covers_all: bool       # no hay cambios después de la firma
    trusted: bool          # el certificado está en la lista de confianza
    summary: str
    fingerprint: str = ""          # huella SHA-256 del certificado del firmante
    issuer: str = ""
    valid_from: str = ""
    valid_until: str = ""
    cert_expired: bool = False
    self_signed: bool = False
    timestamp: str = ""            # fecha del sello de tiempo de un tercero ("" si no tiene)
    timestamp_ok: bool = False
    certified: bool = False        # firma de certificación (bloqueo DocMDP)
    changes: str = ""              # tipo de cambios posteriores a la firma, si los hay
    details: list[str] = dc_field(default_factory=list)


def _name(n) -> str:
    try:
        return n.human_friendly.replace("Common Name: ", "").replace("Organization: ", "")
    except Exception:
        return str(n)


_CHANGES = {"NONE": "ninguno", "LTA_UPDATES": "solo datos de validación", "FORM_FILLING": "relleno de formularios",
            "ANNOTATIONS": "comentarios o anotaciones", "OTHER": "cambios de contenido"}


def verify_signatures(path: PathLike, trusted_certs: list[PathLike] | None = None) -> list[SignatureStatus]:
    """Verifica todas las firmas digitales del PDF.

    Se consideran de confianza los certificados de ``trusted_certs`` y los de la lista del usuario
    (:func:`trust_certificate`).
    """
    from pyhanko.keys import load_cert_from_pemder
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.validation import validate_pdf_signature
    from pyhanko.sign.validation.status import SignatureCoverageLevel
    from pyhanko_certvalidator import ValidationContext

    logging.getLogger("pyhanko").setLevel(logging.CRITICAL)  # los avisos se informan abajo
    logging.getLogger("pyhanko_certvalidator").setLevel(logging.CRITICAL)
    roots = []
    damaged = []
    for c in list(trusted_certs or []) + trusted_certificates():
        try:
            roots.append(load_cert_from_pemder(str(c)))
        except Exception as exc:
            damaged.append(_report_damaged(Path(c), exc))
    vc = ValidationContext(trust_roots=roots, allow_fetching=False)
    now = dt.datetime.now(dt.timezone.utc)
    result = []
    with open(path, "rb") as f:
        reader = PdfFileReader(f, strict=False)
        for sig in reader.embedded_signatures:
            st = validate_pdf_signature(sig, vc, skip_diff=False)
            covers = st.coverage == SignatureCoverageLevel.ENTIRE_FILE
            cert = st.signing_cert
            signer = _name(cert.subject) if cert else "?"
            when = st.signer_reported_dt.isoformat(timespec="seconds") if st.signer_reported_dt else ""
            s = SignatureStatus(sig.field_name, signer, when, False, covers, bool(st.trusted), "")
            if cert:
                validity = cert["tbs_certificate"]["validity"]
                nb, na = validity["not_before"].native, validity["not_after"].native
                s.fingerprint = _fingerprint(cert.dump())
                s.issuer = _name(cert.issuer)
                s.valid_from, s.valid_until = nb.date().isoformat(), na.date().isoformat()
                s.cert_expired = na < now
                s.self_signed = cert.subject == cert.issuer
            ts = getattr(st, "timestamp_validity", None)
            if ts is not None and getattr(ts, "timestamp", None):
                s.timestamp = ts.timestamp.isoformat(timespec="seconds")
                s.timestamp_ok = bool(ts.intact and ts.valid)
            s.certified = sig.docmdp_level is not None
            if not covers:
                s.changes = _CHANGES.get(getattr(getattr(st, "modification_level", None), "name", ""), "cambios")
            ok = bool(st.intact and st.valid)
            s.intact = ok
            docmdp_ok = getattr(st, "docmdp_ok", None)
            if ok and covers:
                msg = "✓ Firma válida: el documento no ha cambiado desde que se firmó."
            elif ok and s.changes in ("ninguno", "solo datos de validación"):
                msg = "✓ Firma válida (después de firmar solo se agregaron datos de validación)."
            elif ok:
                msg = f"Atención: La firma es válida, pero el documento tuvo cambios DESPUÉS de firmarse ({s.changes})."
            else:
                msg = "✗ Firma INVÁLIDA: el contenido firmado fue alterado."
            if ok and not st.trusted:
                msg += " Certificado NO registrado como de confianza: compare la huella con el firmante."
            s.summary = msg
            if ok and s.certified and docmdp_ok is False:
                s.details.append("El firmante bloqueó el documento y aun así fue modificado.")
            if s.cert_expired:
                s.details.append("El certificado del firmante ya venció.")
            if s.timestamp:
                s.details.append(f"Sello de tiempo de un tercero: {s.timestamp} "
                                 f"({'válido' if s.timestamp_ok else 'no verificado'}).")
            else:
                s.details.append("Sin sello de tiempo: la fecha la indicó el equipo del firmante.")
            for d in damaged:
                s.details.append(f"Certificado de confianza dañado, no se tuvo en cuenta: {d}. "
                                 "Bórrelo e impórtelo de nuevo en Certificados de confianza.")
            result.append(s)
    return result


def signer_certificate(path: PathLike, index: int = 0) -> bytes:
    """Certificado (DER) del firmante de la firma ``index``, p. ej. para marcarlo de confianza."""
    from pyhanko.pdf_utils.reader import PdfFileReader
    with open(path, "rb") as f:
        sigs = PdfFileReader(f, strict=False).embedded_signatures
        if not 0 <= index < len(sigs):
            raise ProcesadorPdfError("No existe esa firma")
        return sigs[index].signer_cert.dump()
