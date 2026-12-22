# Axor Black Paper · C1

[Reader](AxorBlackPaper.html) · [Manuscript](AxorBlackPaper.Rmd) · [Pinned implementation](https://github.com/nathan-deepmm/axor/tree/501db0698388cd355fa1f54bd5bb4bd0204667c6/protocol/pilot)

The reader explains one local implementation of the [white paper's rolling vault](../WhitePaper/AxorWhitePaper.html#vault-accounting). The example markets use test tokens, a trusted fixture source and a local EVM. The paper and implementation are independently reviewable; the paper does not import the Solidity tree into this branch.

## Build

Use Pandoc 2.9.2.1. From `BlackPaper`, run `sh build.sh` to regenerate the tracked reader, then `sh build.sh --check` for a byte comparison. Edit the R Markdown source, template or local CSS, not the generated HTML. The reader uses native MathML and the existing Foundation assets. From the repository root, `python3 -m http.server 8000 --bind 127.0.0.1` serves the reader at `/BlackPaper/AxorBlackPaper.html`. To print, enable background graphics, disable browser headers and footers and keep the CSS margins. Check the page breaks in print preview; font availability matters.

## Check the evidence

Use a fresh Linux x86-64 environment with Python 3.11, Beautiful Soup 4 (`beautifulsoup4`), Node 22, npm 11, Git and Pandoc. From this directory, in a shell with `set -e`:

```sh
set -e
work=$(mktemp -d)
git clone --no-checkout https://github.com/nathan-deepmm/axor.git "$work/engine"
git -C "$work/engine" checkout --detach 501db0698388cd355fa1f54bd5bb4bd0204667c6
(
  cd "$work/engine/protocol/pilot"
  npm ci --ignore-scripts --no-audit --no-fund
  npm run verify > "$work/verify.log" 2>&1
)
python3 -B check.py "$work/engine" "$work/verify.log"
```

Use a trusted clean checkout: `check.py` imports its Python models. The script checks the pinned revision, reader rebuild, headings, links, example tables, signed funding, coupon ledger, vault conversions, swap arithmetic, synthetic windows, test counts and the complete gas fixture against the supplied log. It does not run the EVM itself or authenticate logs; run the full command sequence for independent evidence. A different compiler, runtime, chain configuration or test sequence can change the receipts. Inspect differences before revising data. The text also calls out what these local checks cannot establish.
