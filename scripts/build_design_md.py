"""Regenerate SOLUTION_DESIGN.md from the LaTeX source (needs pandoc).

    python scripts/build_design_md.py            # docs/design/main.tex -> SOLUTION_DESIGN.md
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs" / "design" / "main.tex"
OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "SOLUTION_DESIGN.md"
FIGS = {"fig:arch": "architecture", "fig:state": "state-machine", "fig:aws": "aws-deployment"}


def latex_to_md(tex: str) -> str:
    body = tex[tex.index(r"\begin{document}"):]
    body = re.sub(r"\\begin\{titlepage\}.*?\\end\{titlepage\}", "", body, flags=re.S)
    body = re.sub(r"\\begin\{description\}\[[^\]]*\]", r"\\begin{description}", body)
    body = body.replace(r"\tableofcontents", "").replace(r"\newpage", "")
    body = re.sub(r"\\diagram\{([^}]*)\}\{(.*?)\}\{fig:[^}]*\}",
                  lambda m: (f"\n\n\\begin{{quote}}\\textbf{{Figure ({m.group(1)}).}} {m.group(2)} "
                             f"Source: \\texttt{{docs/design/diagrams/{m.group(1)}.puml}}.\\end{{quote}}\n\n"),
                  body, flags=re.S)
    body = body.replace(r"\degC{}", " °C").replace(r"\degC", " °C").replace(r"\code{", r"\texttt{")
    pre = "\\documentclass{article}\\usepackage{booktabs}\\usepackage{tabularx}\\usepackage{enumitem}\n"
    md = subprocess.run(["pandoc", "-f", "latex", "-t", "gfm", "--wrap=none"], input=pre + body,
                        capture_output=True, text=True, check=True).stdout
    md = re.sub(r'<a href="#([^"]+)"[^>]*>(.*?)</a>',
                lambda m: f"({FIGS[m.group(1)]})" if m.group(1) in FIGS else m.group(2), md)
    md = re.sub(r"</?div[^>]*>\n?", "", md)
    for a, b in [("$>$", ">"), ("$\\ge$", "≥"), ("$(n-1)\\times 5$", "(n − 1) × 5"), ("$-40$", "−40"),
                 ("$60$", "60"), ("$-2.0$", "−2.0")]:
        md = md.replace(a, b)
    md = re.sub(r"^## (.*)$", r"### \1", md, flags=re.M)
    n = iter(range(1, 100))
    md = re.sub(r"^# (.*)$", lambda m: f"## {next(n)}. {m.group(1)}", md, flags=re.M)
    md = re.sub(r"(\n\n)([^\n|>#*`\-][^\n]*?)  \n", r"\1**\2**  \n", md)   # description labels
    return re.sub(r"\n{3,}", "\n\n", md)


HEAD = """# Solution Design: Cold-Chain Alerting Engine

Nimbus Freight: sustained-excursion alerting for refrigerated trucks. HCLTech FDE Case Study Challenge, Case 2.

> Generated from `docs/design/main.tex` by `scripts/build_design_md.py` for reading in the repository.
> The PDF exported from the LaTeX source is the formatted version. Diagrams are PlantUML sources in
> `docs/design/diagrams/`.

"""

if __name__ == "__main__":
    OUT.write_text(HEAD + latex_to_md(SRC.read_text(encoding="utf-8")), encoding="utf-8")
    print(f"wrote {OUT}")
