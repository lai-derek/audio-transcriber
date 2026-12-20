"""Formulas in Notes and Summary: found safely, kept exactly, and never mistaken for prices."""

import pytest

from audio_transcriber.math_text import find_formulas, has_formulas, protect


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (r"Phase \(\phi\) here", [(r"\phi", False)]),
        (
            r"\[\phi = \frac{n \times a \times b}{k}\]",
            [(r"\phi = \frac{n \times a \times b}{k}", True)],
        ),
        ("$$\n\\int_0^1 x\\,dx\n$$", [("\n\\int_0^1 x\\,dx\n", True)]),
        ("Energy $E = mc^2$ holds", [("E = mc^2", False)]),
        (
            r"Greek \(\alpha_1 + \beta^2\) and \(\begin{pmatrix}a & b\\c & d\end{pmatrix}\)",
            [
                (r"\alpha_1 + \beta^2", False),
                r"\begin{pmatrix}a & b\\c & d\end{pmatrix}",
            ],
        ),
    ],
)
def test_formulas_with_their_delimiters_are_found(text, found):
    formulas = [(f.tex, f.display) for f in find_formulas(text)]
    expected = [item if isinstance(item, tuple) else (item, False) for item in found]
    assert formulas == expected


@pytest.mark.parametrize(
    "text",
    [
        "It costs $5 and $10.",
        "Pay $ 5 or $x$ later",  # "$x$" has no command, script or relation: plain text.
        "A lone $ sign",
        "`\\(x\\)` in code",
        "```\n\\(not math\\)\n```",
        "An escaped \\\\(x\\\\) stays text",
        "Unclosed \\(x here",
        "A blank line ends it: \\(x\n\ny\\)",
        "\\(\\)",
    ],
)
def test_prices_code_and_literal_text_are_not_formulas(text):
    assert not has_formulas(text)


def test_protect_and_restore_keep_each_formula_byte_for_byte():
    text = "Mean $\\bar{x}_i^2$ and \\[a*b_c*d\\] then `\\(code\\)` and $5."
    protected = protect(text)
    assert "\\" not in protected.text.replace("`\\(code\\)`", "")
    assert "*" not in protected.text and "_" not in protected.text
    assert protected.restore(protected.text) == text
    assert protected.sources == ("$\\bar{x}_i^2$", "\\[a*b_c*d\\]")


def test_placeholders_never_collide_with_the_text():
    protected = protect("MATH word \\(x\\)")
    assert protected.restore(protected.text) == "MATH word \\(x\\)"
    assert protected.restore("no token here") == "no token here"
