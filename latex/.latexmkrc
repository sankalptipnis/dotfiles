# Safe global latexmk defaults (no global -shell-escape for security).
# Modern minted v3 on TeX Live no longer requires -shell-escape; for legacy
# trusted projects that do, add a project-local .latexmkrc instead.
$pdf_mode = 1;
$pdflatex = 'pdflatex -interaction=nonstopmode -synctex=1 %O %S';
$lualatex = 'lualatex -interaction=nonstopmode -synctex=1 %O %S';
$xelatex  = 'xelatex  -interaction=nonstopmode -synctex=1 %O %S';
