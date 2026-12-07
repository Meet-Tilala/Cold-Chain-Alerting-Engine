# Solution design (LaTeX, for Overleaf)

1. Render each `diagrams/*.puml` to PNG with PlantUML, keeping the name:
   `architecture.png`, `state-machine.png`, `aws-deployment.png`.
2. Upload `main.tex` and the `diagrams/` folder (with the PNGs) to an Overleaf project.
3. Compile with pdfLaTeX. Until a PNG is present, a labelled placeholder box is shown instead.
