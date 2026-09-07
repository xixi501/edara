import hashlib, sys, types, tempfile
from pathlib import Path
import pytest
from edara.stage1_docling import DOCLING_REQUESTED_VERSION, PARSER_RESOURCE_FILES, DoclingConfig, parse_local_pdf, select_sections, verify_parser_resources
from edara.errors import ArtifactValidationError


def _fake_docling(monkeypatch, text: str = "# Title\n\n## Method\n\nThe bounded controller is stable."):
    package = types.ModuleType("docling")
    package.__version__ = DOCLING_REQUESTED_VERSION
    converter_module = types.ModuleType("docling.document_converter")

    class Document:
        def export_to_markdown(self):
            return text

    class Converted:
        document = Document()
        status = "success"

    class Converter:
        def __init__(self, **kwargs): pass
        def convert(self, path):
            assert Path(path).is_file()
            return Converted()

    root = Path(tempfile.gettempdir()) / 'parser-resources'
    for name in PARSER_RESOURCE_FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'synthetic parser resource')
    monkeypatch.setenv("EDARA_DOCLING_ARTIFACTS_PATH", str(root))
    models = types.ModuleType("docling.datamodel.base_models")
    models.InputFormat = types.SimpleNamespace(PDF="pdf")
    options = types.ModuleType("docling.datamodel.pipeline_options")
    options.PdfPipelineOptions = lambda **kw: types.SimpleNamespace(**kw)
    options.RapidOcrOptions = lambda **kw: types.SimpleNamespace(**kw)
    accelerator = types.ModuleType("docling.datamodel.accelerator_options")
    accelerator.AcceleratorOptions = lambda **kw: types.SimpleNamespace(**kw)
    monkeypatch.setitem(sys.modules, "docling.datamodel.accelerator_options", accelerator)
    monkeypatch.setitem(sys.modules, "docling.datamodel.base_models", models)
    monkeypatch.setitem(sys.modules, "docling.datamodel.pipeline_options", options)
    converter_module.PdfFormatOption = lambda **kw: types.SimpleNamespace(**kw)
    converter_module.DocumentConverter = Converter
    monkeypatch.setitem(sys.modules, "docling", package)
    monkeypatch.setitem(sys.modules, "docling.document_converter", converter_module)

def _config(**overrides):
    value = {
        "mode": "active",
        "sections": ["title", "method"],
        "max_chars": 30000,
    }
    value.update(overrides)
    return DoclingConfig.from_mapping(value)

def test_non_active_modes_and_fallback_are_rejected():
    for mode in ("off", "shadow"):
        with pytest.raises(ArtifactValidationError):
            DoclingConfig.from_mapping({"mode": mode})
    with pytest.raises(ArtifactValidationError):
        DoclingConfig.from_mapping({"mode": "active", "allow_fallback": True})

def test_docling_success_sections_limits_and_provenance(tmp_path, monkeypatch):
    _fake_docling(
        monkeypatch,
        "# Title\n\n## Abstract\nignore\n\n## Method\nThe bounded controller is stable and local.\n\n## Conclusion\nend",
    )
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-local-fixture")
    result = parse_local_pdf(pdf, _config(max_chars=45), run_dir=tmp_path)
    assert result.status == "succeeded"
    assert result.parser == "docling"
    assert result.parser_version == DOCLING_REQUESTED_VERSION
    assert result.actual_chars == len(result.text) <= 45
    assert "The bounded controller" in result.text
    assert "ignore" not in result.text
    assert result.input_sha256 == hashlib.sha256(pdf.read_bytes()).hexdigest()
    assert result.source_text_sha256 == hashlib.sha256(result.text.encode()).hexdigest()

def test_docling_stages_non_ascii_windows_path_and_cleans_temp(tmp_path, monkeypatch):
    _fake_docling(monkeypatch)
    temp_root = Path(__import__("tempfile").gettempdir())
    staged_before = set(temp_root.glob("edara-docling-*/input.pdf"))
    source_dir = tmp_path / "论文输入"
    source_dir.mkdir()
    pdf = source_dir / "paper.pdf"
    pdf.write_bytes(b"%PDF-local-fixture")
    seen: list[str] = []

    class Converter:
        def __init__(self, **kwargs): pass
        def convert(self, path):
            seen.append(path)
            assert Path(path).is_file()
            assert all(ord(char) < 128 for char in path)
            return types.SimpleNamespace(
                status="success",
                document=types.SimpleNamespace(
                    export_to_markdown=lambda: "# Title\n\n## Method\nThe bounded controller is stable."
                )
            )

    module = sys.modules["docling.document_converter"]
    monkeypatch.setattr(module, "DocumentConverter", Converter)
    result = parse_local_pdf(pdf, _config(), run_dir=tmp_path)
    assert result.status == "succeeded"
    assert seen and all(ord(char) < 128 for char in seen[0])
    assert set(temp_root.glob("edara-docling-*/input.pdf")) == staged_before

def test_docling_missing_dependency_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr("edara.stage1_docling._import_converter", lambda: (None, "", "dependency_missing"))
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-local-fixture")
    result = parse_local_pdf(pdf, _config())
    assert result.status == "unavailable"
    assert result.error == "dependency_missing"
    assert not result.usable

def test_empty_and_corrupt_pdf_fail_closed(tmp_path, monkeypatch):
    _fake_docling(monkeypatch)
    empty = tmp_path / "empty.pdf"
    empty.write_bytes(b"")
    assert parse_local_pdf(empty, _config()).error == "empty_pdf"

    converter_module = types.ModuleType("docling.document_converter")
    package = types.ModuleType("docling")
    package.__version__ = DOCLING_REQUESTED_VERSION

    class Broken:
        def __init__(self, **kwargs): pass
        def convert(self, path):
            raise ValueError("corrupt")

    converter_module.PdfFormatOption = lambda **kw: types.SimpleNamespace(**kw)
    converter_module.DocumentConverter = Broken
    monkeypatch.setitem(sys.modules, "docling", package)
    monkeypatch.setitem(sys.modules, "docling.document_converter", converter_module)
    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"not a pdf")
    result = parse_local_pdf(corrupt, _config())
    assert result.status == "failed"
    assert result.error.startswith("parse_failed:")

def test_docling_is_active_by_default_without_fallback():
    config = DoclingConfig.from_config({})
    assert config.mode == "active"
    assert config.allow_fallback is False
    assert config.fallback_parser is None

def test_select_sections_keeps_exact_source_spans():
    source = "# Title\n\n## Method\nExact mechanism sentence.\n\n## Conclusion\nOther."
    selected = select_sections(source, ["method"])
    assert selected.startswith("## Method\nExact mechanism sentence.\n")
    assert "Exact mechanism sentence." in selected


def test_unprepared_docling_resources_do_not_construct_converter(monkeypatch, tmp_path):
    _fake_docling(monkeypatch)
    monkeypatch.delenv("EDARA_DOCLING_ARTIFACTS_PATH", raising=False)
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-fixture")
    result = parse_local_pdf(pdf)
    assert result.status == "unavailable"
    assert result.error == "resources_missing"


def test_parser_resources_bind_bytes_and_reject_missing_or_substituted_assets(tmp_path, monkeypatch):
    import json
    from edara.stage1_docling import _import_converter
    _fake_docling(monkeypatch)
    root = Path(__import__('os').environ['EDARA_DOCLING_ARTIFACTS_PATH'])
    entries = [dict(path=name, sha256=hashlib.sha256((root/name).read_bytes()).hexdigest())
        for name in PARSER_RESOURCE_FILES]
    manifest = root/'resource-manifest.json'
    manifest.write_text(json.dumps(dict(docling_version=DOCLING_REQUESTED_VERSION, files=entries)))
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    verify_parser_resources(root, digest)
    with pytest.raises(ArtifactValidationError, match='frozen identity'):
        verify_parser_resources(root, '0'*64)
    (root/PARSER_RESOURCE_FILES[-1]).write_bytes(b'substituted')
    with pytest.raises(ArtifactValidationError, match='frozen identity'):
        verify_parser_resources(root, digest)
    (root/PARSER_RESOURCE_FILES[-1]).unlink()
    assert _import_converter()[2] == 'resources_missing'


def test_parser_explicitly_uses_local_onnx_cpu_without_backend_fallback(monkeypatch):
    from edara.stage1_docling import _import_converter
    _fake_docling(monkeypatch)
    seen = {}
    def capture(**kwargs):
        seen.update(kwargs)
        return types.SimpleNamespace(**kwargs)
    monkeypatch.setattr(sys.modules['docling.datamodel.pipeline_options'], 'PdfPipelineOptions', capture)
    assert _import_converter()[0] is not None
    assert seen['ocr_options'].backend == 'onnxruntime'
    assert seen['accelerator_options'].device == 'cpu'
    assert seen['accelerator_options'].num_threads == 4
    assert seen['enable_remote_services'] is False
    assert (seen['ocr_batch_size'],seen['layout_batch_size'],seen['table_batch_size']) == (1,1,1)
    assert seen['queue_max_size'] == 2


@pytest.mark.parametrize('status', ['partial_success', 'failure', None])
def test_incomplete_pdf_conversion_cannot_supply_source_text(tmp_path, monkeypatch, status):
    _fake_docling(monkeypatch)
    class Incomplete:
        def __init__(self, **kwargs):pass
        def convert(self, path):
            return types.SimpleNamespace(status=status,document=types.SimpleNamespace(
                export_to_markdown=lambda:'# Method\nOnly the pages that happened to parse.'))
    monkeypatch.setattr(sys.modules['docling.document_converter'],'DocumentConverter',Incomplete)
    path=tmp_path/'partial.pdf';path.write_bytes(b'%PDF-synthetic-partial')
    result=parse_local_pdf(path,_config(),run_dir=tmp_path)
    assert result.status=='failed' and result.error=='conversion_incomplete'
    assert not result.usable and not result.text and not result.source_text_sha256
    assert result.input_sha256==hashlib.sha256(path.read_bytes()).hexdigest()


def test_native_parser_does_not_assume_old_workspace_depth(monkeypatch):
    from edara.agent.research_evidence_skills import DoclingDocumentParser
    from edara.stage1_docling import DoclingParseResult
    def parse(path, config, *, process_root):
        assert process_root is None
        return DoclingParseResult(input_path=path.name, status="unavailable", error="fixture")
    monkeypatch.setattr("edara.pdf_process.parse_isolated_pdf", parse)
    assert DoclingDocumentParser().parse(Path("a.pdf"))["status"] == "unavailable"
