"""Reading text in photos and searching it. Fake Azure and Claude clients: no API calls."""

import io
from types import SimpleNamespace as NS

import pytest
from PIL import Image

from app import ocr
from app.db import connect
from app.embedding import photo_text
from app.repository import Filters, search_metadata, text_lines


def span(offset, length):
    return NS(offset=offset, length=length)


def azure_result():
    # One 1000x500 page, "江爸豆花" (two words) and "BRLO", plus an empty line.
    words = [
        NS(content="江爸", span=span(0, 2), confidence=0.99),
        NS(content="豆花", span=span(2, 2), confidence=0.81),
        NS(content="BRLO", span=span(5, 4), confidence=0.95),
    ]
    lines = [
        NS(content="江爸豆花", polygon=[100, 50, 300, 50, 300, 100, 100, 100], spans=[span(0, 4)]),
        NS(content="BRLO", polygon=None, spans=[span(5, 4)]),
        NS(content="  ", polygon=None, spans=[]),
    ]
    return NS(pages=[NS(width=1000, height=500, words=words, lines=lines)])


def test_azure_lines_get_fractional_polygons_and_lowest_word_confidence():
    lines = ocr.lines_from_result(azure_result())
    assert [l.content for l in lines] == ["江爸豆花", "BRLO"]
    assert lines[0].polygon == [0.1, 0.1, 0.3, 0.1, 0.3, 0.2, 0.1, 0.2]
    assert lines[0].confidence == pytest.approx(0.81)
    assert lines[1].polygon is None and lines[1].confidence == pytest.approx(0.95)


def test_azure_reader_sends_prebuilt_read_with_the_image_bytes():
    class FakeClient:
        def begin_analyze_document(self, model_id, body):
            self.model_id, self.body = model_id, body
            return NS(result=azure_result)

    client = FakeClient()
    reader = ocr.AzureReader(client=client, image_loader=lambda path: b"jpeg-bytes")
    lines = reader.read(1, "/photos/sign.jpg")
    assert client.model_id == "prebuilt-read"
    assert client.body.bytes_source == b"jpeg-bytes"
    assert len(lines) == 2 and reader.engine == "azure-document-intelligence"


def test_image_sent_to_azure_has_no_exif_and_is_scaled(tmp_path):
    exif = Image.Exif()
    exif[0x8825] = {2: (25.0, 2.0, 0.0)}  # GPS latitude
    exif[0x010F] = "Camera"
    path = tmp_path / "big.jpg"
    Image.new("RGB", (4000, 3000), "white").save(path, exif=exif)
    sent = Image.open(io.BytesIO(ocr._jpeg_without_exif(path)))
    assert max(sent.size) == ocr.AZURE_SIZE
    assert not sent.getexif()


def test_claude_reader_keeps_lines_and_rejects_unusable_replies(tmp_path):
    Image.new("RGB", (40, 30)).save(tmp_path / "7.jpg")

    def client(stop_reason, lines):
        def parse(**request):
            return NS(stop_reason=stop_reason, parsed_output=lines and ocr.PhotoText(lines=lines))
        return NS(messages=NS(parse=parse))

    reader = ocr.ClaudeReader(client("end_turn", ["LOTTERIA", " ", "ロッテリア "]), thumb_dir=tmp_path)
    assert [l.content for l in reader.read(7, "x")] == ["LOTTERIA", "ロッテリア"]
    with pytest.raises(ValueError):
        ocr.ClaudeReader(client("refusal", None), thumb_dir=tmp_path).read(7, "x")


@pytest.fixture
def conn():
    connection = connect()
    for table in ("photos", "photo_text_lines"):
        connection.execute(f"CREATE TEMP TABLE {table} (LIKE public.{table} INCLUDING ALL)")
    yield connection
    connection.rollback()
    connection.close()


def add(conn, name, text=None):
    photo_id = conn.execute(
        "INSERT INTO photos (file_path, ai_description, embedding) VALUES (%s, %s, %s) RETURNING id",
        (name, name, [0.1] * 384),
    ).fetchone()[0]
    if text is not None:
        ocr.save(conn, photo_id, [ocr.TextLine(t) for t in text.split("\n")], "test")
    return photo_id


class ListReader:
    engine = "fake"

    def __init__(self, texts):
        self.texts = texts

    def read(self, photo_id, file_path):
        if self.texts[file_path] is None:
            raise TimeoutError("service busy")
        return [ocr.TextLine(t, [0, 0, 1, 0, 1, 1, 0, 1], 0.9) for t in self.texts[file_path]]


def test_scan_saves_lines_clears_the_vector_and_survives_failures(conn):
    sign, plain, broken = add(conn, "sign"), add(conn, "plain"), add(conn, "broken")
    report = ocr.scan_pending(conn, ListReader({"sign": ["江爸豆花", "營業中"], "plain": [], "broken": None}))
    assert (report.scanned, report.with_text, [f[0] for f in report.failed]) == (2, 1, [broken])

    rows = dict((r[0], r[1:]) for r in conn.execute("SELECT id, ocr_text, embedding IS NULL, text_scanned FROM photos"))
    assert rows[sign] == ("江爸豆花\n營業中", True, True)
    assert rows[plain] == (None, True, True)
    assert rows[broken] == (None, False, False)  # retried next time
    engine, lines = text_lines(conn, sign)
    assert engine == "fake" and [l["content"] for l in lines] == ["江爸豆花", "營業中"]
    assert lines[0]["polygon"] == [0, 0, 1, 0, 1, 1, 0, 1]

    assert ocr.scan_pending(conn, ListReader({})).scanned == 0  # nothing pending


def test_text_filter_ignores_case_and_spaces_and_treats_wildcards_as_text(conn):
    bosco = add(conn, "bosco", "BOSCO VERDE\nvegan")
    add(conn, "tofu", "江爸 豆花")
    percent = add(conn, "percent", "50% OFF")
    add(conn, "none")

    def found(*words):
        return sorted(r["id"] for r in search_metadata(conn, Filters(text=words)))

    assert found("Bosco Verde") == [bosco]
    assert len(found("江爸豆花")) == 1
    assert found("bosco", "vegan") == [bosco]
    assert found("bosco", "lotteria") == []
    assert found("50%") == [percent]
    assert found("%") == [percent]  # not "match everything"


def test_photo_text_goes_into_the_embedding_input():
    assert photo_text("夜市小吃攤", "夜市", "江爸豆花\n營業中") == "夜市小吃攤 標籤：夜市 照片中的文字：江爸豆花 營業中"
    assert photo_text("海邊", None, None) == "海邊"
