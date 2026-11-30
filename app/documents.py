from base64 import b64decode
from dataclasses import dataclass
from datetime import date
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import warnings
from zipfile import ZIP_DEFLATED, ZipFile

from defusedxml.ElementTree import fromstring
from lxml import etree
import olefile
from PIL import Image
from pypdf import PdfReader, PdfWriter

MAX_FILE = 8 * 1024 * 1024
MAX_TEXT = 32 * 1024
MAX_OCR_PAGES = 5
MAX_PIXELS = 16_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
TEMPLATE_DIR = Path(__file__).with_name("templates")
KEY = re.compile(r"\{\{ ([a-z_]+) \}\}")
MIME = {
    ".txt": "text/plain",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}

def validate_text(data):
    if len(data) > MAX_TEXT:
        raise ValueError("Текст должен занимать не более 32 КБ.")
    try:
        value = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        value = data.decode("cp1251")
    if not re.search(r"[^\W_]{2,}", value) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", value):
        raise ValueError("Загрузите непустой текст в UTF-8 или Windows-1251.")
    return value

def check_docx(blob):
    if not blob.startswith(b"PK\x03\x04"):
        raise ValueError
    with ZipFile(BytesIO(blob)) as archive:
        entries = archive.infolist()
        names = archive.namelist()
        if len(entries) > 250 or len(set(names)) != len(names):
            raise ValueError
        if sum(e.file_size for e in entries) > 32 * 1024 * 1024:
            raise ValueError
        for e in entries:
            path = PurePosixPath(e.filename)
            if (path.is_absolute() or ".." in path.parts or "\\" in e.filename
                    or e.flag_bits & 1 or e.file_size > MAX_FILE
                    or e.file_size > max(1024 * 1024, 200 * e.compress_size)):
                raise ValueError
        if archive.testzip() is not None:
            raise ValueError
        content = fromstring(archive.read("[Content_Types].xml"))
        if not any(e.get("PartName") == "/word/document.xml" and e.get("ContentType") ==
                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
                   for e in content):
            raise ValueError
        for n in names:
            if n.lower().endswith((".xml", ".rels")):
                parsed = fromstring(archive.read(n), forbid_dtd=True)
                if n == "word/document.xml" and (parsed.tag != WORD + "document" or parsed.find(WORD + "body") is None):
                    raise ValueError
        if "word/document.xml" not in names or "_rels/.rels" not in names:
            raise ValueError

def check_doc(blob):
    if not blob.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        raise ValueError
    with olefile.OleFileIO(BytesIO(blob), raise_defects=olefile.DEFECT_INCORRECT) as doc:
        header = doc.openstream("WordDocument").read(32)
        if len(header) != 32 or header[:2] != b"\xec\xa5":
            raise ValueError
        flags = int.from_bytes(header[10:12], "little")
        if flags & 0x8100 or not doc.openstream("1Table" if flags & 0x0200 else "0Table").read(1):
            raise ValueError

def check_pdf(blob):
    if not re.match(rb"%PDF-[12]\.\d[\r\n]", blob) or not blob.rstrip().endswith(b"%%EOF"):
        raise ValueError
    pdf = PdfReader(BytesIO(blob), strict=True)
    if pdf.is_encrypted or not 1 <= len(pdf.pages) <= 100:
        raise ValueError
    for page in pdf.pages:
        if page.get("/Type") != "/Page":
            raise ValueError
    return pdf

def check_image(blob, expected):
    magic = b"\x89PNG\r\n\x1a\n" if expected == "PNG" else b"\xff\xd8\xff"
    if not blob.startswith(magic):
        raise ValueError
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(BytesIO(blob), formats=(expected,)) as img:
            width, height = img.size
            if min(width, height) < 32 or max(width, height) > 6000 or width * height > MAX_PIXELS:
                raise ValueError
            if getattr(img, "n_frames", 1) != 1:
                raise ValueError
            img.verify()
        with Image.open(BytesIO(blob), formats=(expected,)) as img:
            img.load()

@dataclass(frozen=True)
class FileWithText:
    file: str | tuple[str, bytes]
    text: str


def validate_source(source):
    if not isinstance(source, dict) or any(not isinstance(value, str) for value in source.values()):
        raise ValueError("Укажите текст или выберите файл.")
    if set(source) == {"text"}:
        return validate_text(source["text"].encode())
    if set(source) - {"text"} != {"name", "mime", "base64"}:
        raise ValueError("Укажите текст или выберите файл.")
    text = validate_text(source["text"].encode()) if "text" in source else None
    file = validate_file(source)
    return FileWithText(file, text) if text is not None else file


def validate_file(source):
    ext = PurePosixPath(source["name"]).suffix.lower()
    if ext not in MIME:
        raise ValueError("Допустимые форматы: TXT, DOC, DOCX, PDF, PNG и JPEG.")
    allowed_mime = {MIME[ext], "application/octet-stream"}
    if ext == ".docx":
        allowed_mime.add("application/zip")
    if ext == ".doc":
        allowed_mime.add("application/x-ole-storage")
    if source["mime"] not in allowed_mime:
        raise ValueError("Тип файла не соответствует расширению.")
    try:
        blob = b64decode(source["base64"], validate=True)
        if not 0 < len(blob) <= MAX_FILE:
            raise ValueError("Допустимый размер файла от 1 байта до 8 МБ.")
        if ext == ".txt":
            return validate_text(blob)
        elif ext == ".docx":
            check_docx(blob)
        elif ext == ".doc":
            check_doc(blob)
        elif ext in (".png", ".jpg", ".jpeg"):
            check_image(blob, "PNG" if ext == ".png" else "JPEG")
    except Exception as exc:
        raise ValueError("Файл повреждён, не соответствует типу или выходит за допустимые пределы.") from exc
    return ext, blob

def substitute_runs(runs, values):
    # A Word edit can split a placeholder across several runs. Replace it in the
    # first run of the match and keep the surrounding run formatting intact.
    chars = [(char, index) for index, run in enumerate(runs) for char in (run.text or "")]
    text = "".join(char for char, _ in chars)
    matches = list(KEY.finditer(text))
    if not matches:
        return
    pieces = [[] for _ in runs]
    position = 0
    for match in matches:
        for char, index in chars[position:match.start()]:
            pieces[index].append(char)
        pieces[chars[match.start()][1]].append(values[match[1]])
        position = match.end()
    for char, index in chars[position:]:
        pieces[index].append(char)
    for run, piece in zip(runs, pieces):
        run.text = "".join(piece) or None


def render(kind, values):
    values = dict(values)
    stamped = date.fromisoformat(values["contract_date"])
    months = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля",
              "августа", "сентября", "октября", "ноября", "декабря")
    values["contract_date"] = f"«{stamped.day:02d}» {months[stamped.month - 1]} {stamped.year} г."
    if kind == "ip":
        values["partner_name"] = "ИП " + values["entrepreneur_name"]
    elif not values["partner_name"]:
        values["partner_name"] = values["full_name"]
    for key in ("tax_clause", "representation_clause"):
        if values.get(key):
            values[key] = ", " + values[key].lstrip(", ")
    output = BytesIO()
    with ZipFile(TEMPLATE_DIR / (kind + ".docx")) as original, ZipFile(output, "w", ZIP_DEFLATED) as result:
        for entry in original.infolist():
            data = original.read(entry)
            if entry.filename == "word/document.xml":
                root = etree.fromstring(data, parser=etree.XMLParser(resolve_entities=False, no_network=True))
                for para in list(root.iter(WORD + "p")):
                    runs = list(para.iter(WORD + "t"))
                    line = "".join(run.text or "" for run in runs)
                    if (("{{ phone }}" in line and not values["phone"])
                            or ("{{ okpo }}" in line and not values.get("okpo"))):
                        para.getparent().remove(para)
                        continue
                    substitute_runs(runs, values)
                    if "{{ signer }}" not in line and line.startswith("Партнер  ___"):
                        runs[-1].text = (runs[-1].text or "") + " / " + values["signer"]
                data = etree.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)
                if b"{{" in data or b"}}" in data:
                    raise RuntimeError("Unresolved template fields")
            result.writestr(entry, data)
    return output.getvalue()


def write_pdf_pages(directory):
    pdf = check_pdf((directory / "source.pdf").read_bytes())
    pages = []
    text_size = 0
    scans = 0
    for index, page in enumerate(pdf.pages):
        text = page.extract_text(extraction_mode="layout").strip() if "/Contents" in page else ""
        if re.search(r"[^\W_]{2,}", text):
            text_size += len(text.encode()) + 1
            if text_size > MAX_TEXT:
                raise ValueError
            pages.append(text)
            continue
        scans += 1
        if scans > MAX_OCR_PAGES:
            (directory / "pages.json").write_text("null", encoding="utf-8")
            return
        writer = PdfWriter()
        writer.add_page(page, excluded_keys=("/Annots", "/AA", "/B"))
        writer.write(directory / f"page-{index}.pdf")
        pages.append(index)
    (directory / "pages.json").write_text(json.dumps(pages, ensure_ascii=False), encoding="utf-8")


def run_converter(command, directory, output_limit, deadline):
    # Restrict the untrusted converter before it sees the file. Keep cloud keys
    # out of its environment and use a private temporary working directory.
    remaining = min(6, deadline - monotonic())
    if remaining <= 0:
        raise ValueError("Истекло время чтения документа.")
    with (directory / "output").open("wb") as output:
        try:
            subprocess.run(
                ["prlimit", "--as=134217728", "--cpu=5", f"--fsize={output_limit}",
                 "--core=0", "--", *command],
                cwd=directory, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(directory)},
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL,
                timeout=remaining, check=True,
            )
        except subprocess.TimeoutExpired:
            raise ValueError("Истекло время чтения документа.") from None
        except (subprocess.CalledProcessError, OSError):
            raise ValueError("Не удалось прочитать документ в допустимых пределах.") from None


def extract_text(source, recognize, deadline):
    if isinstance(source, FileWithText):
        file_text = extract_text(source.file, recognize, deadline)
        if len(file_text.encode()) + len(source.text.encode()) > 2 * MAX_TEXT:
            raise ValueError("Текст файла и дополнения вместе превышает 64 КБ.")
        return f"Текст файла:\n{file_text}\n\nДополнительный текст пользователя:\n{source.text}"
    if isinstance(source, str):
        return source
    ext, blob = source
    if ext == ".docx":
        with ZipFile(BytesIO(blob)) as archive:
            root = fromstring(archive.read("word/document.xml"), forbid_dtd=True)
        paragraphs = []
        for paragraph in root.iter(WORD + "p"):
            paragraphs.append("".join(
                (node.text or "") if node.tag == WORD + "t" else " "
                for node in paragraph.iter() if node.tag in {WORD + "t", WORD + "tab", WORD + "br"}
            ))
        return require_extracted_text(paragraphs)
    if ext in (".png", ".jpg", ".jpeg"):
        return require_extracted_text([recognize(blob, "PNG" if ext == ".png" else "JPEG", deadline)])
    with TemporaryDirectory() as work:
        directory = Path(work)
        if ext == ".doc":
            (directory / "source.doc").write_bytes(blob)
            run_converter(["antiword", "-m", "UTF-8.txt", "source.doc"], directory, MAX_TEXT + 1, deadline)
            return require_extracted_text([(directory / "output").read_text(encoding="utf-8")])
        (directory / "source.pdf").write_bytes(blob)
        run_converter([sys.executable, "-B", str(Path(__file__).resolve())], directory, MAX_FILE, deadline)
        pages = json.loads((directory / "pages.json").read_text(encoding="utf-8"))
        if pages is None:
            raise ValueError(f"В PDF допустимо не более {MAX_OCR_PAGES} страниц без текстового слоя.")
        return require_extracted_text(
            page if isinstance(page, str) else recognize((directory / f"page-{page}.pdf").read_bytes(), "application/pdf", deadline)
            for page in pages
        )


def require_extracted_text(parts):
    lines = []
    size = 0
    for part in parts:
        # Some PDF and Word converters use form feeds for page breaks.
        part = part.replace("\f", "\n").strip()
        size += len(part.encode()) + bool(lines)
        if size > MAX_TEXT:
            raise ValueError("Извлечённый текст превышает 32 КБ.")
        lines.append(part)
    text = "\n".join(lines)
    if not re.search(r"[^\W_]{2,}", text):
        raise ValueError("Не удалось найти читаемый текст. Загрузите другую карточку или заполните поля вручную.")
    return text


if __name__ == "__main__":
    write_pdf_pages(Path.cwd())
