"""The render_image tool attaches PNGs drawn by configured renderers."""

from unittest.mock import Mock

import pytest

from chatom.agent import BackendToolset
from chatom.tests.test_agent import _MockBackend

PNG = b"\x89PNG\r\n\x1a\nimage"


class FakeRenderer:
    def __init__(self, name="graphviz", result=PNG, error=None):
        self.name = name
        self.description = f"{name} source"
        self.result = result
        self.error = error
        self.sources = []

    async def render(self, source):
        self.sources.append(source)
        if self.error is not None:
            raise self.error
        return self.result


def _call(toolset, **args):
    return toolset.call("render_image", {"channel": {"id": "C1"}, "renderer": "graphviz", "source": "digraph { a -> b }", **args})


def test_offered_only_with_renderers():
    assert "render_image" not in BackendToolset(_MockBackend()).tool_definitions()
    assert "render_image" in BackendToolset(_MockBackend(), image_renderers=[FakeRenderer()]).tool_definitions()


def test_read_only_toolset_does_not_offer_it():
    assert "render_image" not in BackendToolset(_MockBackend(), read_only=True, image_renderers=[FakeRenderer()]).tool_definitions()


def test_description_lists_each_renderer():
    toolset = BackendToolset(_MockBackend(), image_renderers=[FakeRenderer("graphviz"), FakeRenderer("svg")])

    description = toolset.tool_definitions()["render_image"].description

    assert "\n- graphviz: graphviz source" in description and "\n- svg: svg source" in description


@pytest.mark.asyncio
async def test_renders_and_uploads_the_png():
    backend, renderer, observer = _MockBackend(), FakeRenderer(), Mock()

    result = await _call(BackendToolset(backend, image_renderers=[renderer], on_sent=observer), content="Here it is")

    assert result["ok"] and result["filename"] == "diagram.png" and result["size"] == len(PNG)
    assert renderer.sources == ["digraph { a -> b }"]
    assert backend.uploaded[0]["filename"] == "diagram.png"
    observer.assert_called_once()


@pytest.mark.asyncio
async def test_a_renderer_error_goes_back_to_the_model():
    backend = _MockBackend()
    renderer = FakeRenderer(error=ValueError("syntax error in line 1 near '->'"))

    result = await _call(BackendToolset(backend, image_renderers=[renderer]))

    assert result == {"error": "render_failed", "message": "syntax error in line 1 near '->'"}
    assert not backend.uploaded


@pytest.mark.asyncio
async def test_other_renderer_failures_are_reported_without_detail():
    result = await _call(BackendToolset(_MockBackend(), image_renderers=[FakeRenderer(error=OSError("/secret/path missing"))]))

    assert result == {"error": "render_failed", "message": "Rendering or upload failed (OSError)."}


@pytest.mark.asyncio
async def test_output_that_is_not_png_is_not_uploaded():
    backend = _MockBackend()

    result = await _call(BackendToolset(backend, image_renderers=[FakeRenderer(result=b"<svg/>")]))

    assert result["error"] == "render_failed" and not backend.uploaded


@pytest.mark.asyncio
async def test_unknown_renderer_names_the_configured_ones():
    result = await _call(BackendToolset(_MockBackend(), image_renderers=[FakeRenderer("graphviz"), FakeRenderer("svg")]), renderer="mermaid")

    assert result == {"error": "unknown_renderer", "message": "Use one of these renderers: graphviz, svg."}


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", ["../diagram.png", "diagram.svg"])
async def test_filename_must_be_a_bare_png_name(filename):
    renderer = FakeRenderer()

    result = await _call(BackendToolset(_MockBackend(), image_renderers=[renderer]), filename=filename)

    assert result["error"] == "invalid_file" and not renderer.sources
