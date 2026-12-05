"""T55 acceptance 4 (rendering half): a script is rendered without active content."""

from __future__ import annotations

import re

import pytest

from cyberrange.knowledge import render_markdown, safe_href


def test_script_element_is_escaped_not_executed() -> None:
    html = render_markdown(
        "# T\n\nhello <script>alert(1)</script> world\n\n<img src=x onerror=alert(1)>"
    )
    assert "<script" not in html.lower()
    assert "&lt;script&gt;" in html
    assert not re.search(r"<img\b", html)
    assert "onerror" in html  # present only as inert escaped text
    assert "<" not in re.sub(
        r"</?(h\d|p|strong|em|code|pre|ul|ol|li|a|blockquote|hr)\b[^>]*>", "", html
    )


@pytest.mark.parametrize(
    "target",
    [
        "javascript:alert(1)",
        "JaVaScRiPt:alert(1)",
        "java%0ascript:alert(1)",
        "&#106;avascript:alert(1)",
        "&#x6A;avascript&colon;alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "//evil.example/x",
        "/relative/path",
        "file:///etc/passwd",
        "http://user:pw@host/",
        "https:///nohost",
        "mailto://x",
    ],
)
def test_links_outside_the_allow_list_are_refused(target: str) -> None:
    html = render_markdown(f"see [click me]({target}) now")
    assert "<a " not in html
    assert not re.search(r'href\s*=\s*"?\s*(javascript|data|vbscript)', html, re.I)
    assert "click me" in html


def test_javascript_link_with_whitespace_obfuscation_is_refused() -> None:
    assert safe_href("java\tscript:alert(1)") is None
    assert safe_href("java script:alert(1)") is None
    assert safe_href(" javascript:alert(1)") is None
    assert safe_href("\x01javascript:alert(1)") is None


def test_allowed_schemes_become_links_with_safe_attributes() -> None:
    html = render_markdown(
        "[a](https://example.org/x?a=1&b=2) [b](http://example.org/) [c](mailto:me@example.org) "
        "[d](#section)"
    )
    assert html.count("<a ") == 4
    assert 'href="https://example.org/x?a=1&amp;b=2"' in html
    assert 'rel="noopener noreferrer nofollow"' in html
    assert 'href="mailto:me@example.org"' in html
    assert 'href="#section"' in html


def test_quotes_in_a_url_cannot_break_out_of_the_attribute() -> None:
    html = render_markdown('[x](https://e.org/"onmouseover="alert(1))')
    assert 'onmouseover="' not in html.replace("&quot;", "")
    assert re.findall(r"<a [^>]*>", html) == [] or '" onmouseover' not in html


def test_images_are_never_embedded() -> None:
    html = render_markdown("![logo](https://tracker.example/pixel.png)")
    assert "<img" not in html and "tracker.example" not in html
    assert "[image: logo]" in html


def test_emphasis_inside_a_url_is_not_interpreted() -> None:
    html = render_markdown("[x](https://e.org/_a_/**b**/c)")
    assert 'href="https://e.org/_a_/**b**/c"' in html


def test_blocks_render() -> None:
    html = render_markdown(
        "# H1\n\n## H2\n\ntext with **bold**, *it* and `<code>`\n\n1. one\n2. two\n\n- a\n- b\n\n"
        "> quoted\n\n---\n\n```\n<b>raw</b>\n```\n"
    )
    for fragment in (
        "<h1>H1</h1>",
        "<h2>H2</h2>",
        "<strong>bold</strong>",
        "<em>it</em>",
        "<code>&lt;code&gt;</code>",
        "<ol><li>one</li><li>two</li></ol>",
        "<ul><li>a</li><li>b</li></ul>",
        "<blockquote><p>quoted</p></blockquote>",
        "<hr>",
        "<pre><code>&lt;b&gt;raw&lt;/b&gt;</code></pre>",
    ):
        assert fragment in html


def test_a_document_over_the_limit_is_refused_before_rendering() -> None:
    with pytest.raises(ValueError):
        render_markdown("x" * (256 * 1024 + 1))
