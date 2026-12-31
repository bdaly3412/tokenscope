# Reproducing the review

All captures use the same synthetic homes at 1440 × 960 CSS pixels, 1× scale, full document. The optional narrow capture is an expanded 390px session investigation. Browser shell and desktop use separate host tokens. No usage data, credentials or ledgers are included.

[Compare screenshots](index.html) · [Redesign notes and history](../dashboard-redesign.md) · [Raw measurements](runs/)

Run from the redesigned repository root on Windows with PowerShell 7, Git, Node 24 and a Python environment containing TokenScope test dependencies, FastAPI, uvicorn and psutil. The command below uses a fresh scratch directory. Four generated homes and Chromium require additional disk space. Port 18126 must be free. The production application needs none of the benchmark packages.

```powershell
$ErrorActionPreference = 'Stop'
$root = (Get-Location).Path
$env:PYTHON = (Resolve-Path .venv/Scripts/python.exe).Path
$d = (New-Item -ItemType Directory -Path (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))).FullName
Copy-Item docs/profiler-evidence/harness/* $d
Copy-Item scripts/desktop_bench "$d/bench" -Recurse
New-Item -Type Directory "$d/original"
git archive -o "$d/base.tar" 9745b80 tokenscope dashboard desktop
tar -xf "$d/base.tar" -C "$d/original"
& $env:PYTHON "$d/prepare.py"
if ($LASTEXITCODE) { throw 'Demo generation failed' }
Push-Location $d
try {
  npm install playwright@1.66.1 axe-core@4.14.1 esbuild@0.28.2 react@18.3.1 react-dom@18.3.1
  npx playwright install chromium --only-shell
  npx esbuild bench/vendor-entry.js --bundle --minify --format=esm --outfile=bench/static/vendor.js
  $clock = 'from tokenscope import dashboard_data' + [Environment]::NewLine + 'dashboard_data.time = types.SimpleNamespace(time=lambda: 1797856800, strftime=dashboard_data.time.strftime, gmtime=dashboard_data.time.gmtime)'
  (Get-Content bench/serve.py -Raw).Replace('import uvicorn  #', $clock + [Environment]::NewLine + 'import uvicorn  #') | Set-Content bench/serve.py
} finally { Pop-Location }
foreach ($i in 1..7) {
  $labels = if ($i -le 3) { 'before','after' } else { 'after','before' }
  foreach ($label in $labels) {
    if ($label -eq 'before') { Push-Location "$d/original" }
    try {
      $sizes = if ($i -gt 3) { '65' }
      node "$d/check.cjs" $label $sizes > "$d/$label$i.log"
      if ($LASTEXITCODE) { throw 'Standalone check failed' }
    } finally { if ($label -eq 'before') { Pop-Location } }
  }
}
foreach ($i in 1..3) {
  foreach ($label in 'before','after') {
    if ($label -eq 'before') { Push-Location "$d/original" }
    try {
      node "$d/plugins.cjs" $label > "$d/host-$label$i.txt"
      if ($LASTEXITCODE) { throw 'Host check failed' }
    } finally { if ($label -eq 'before') { Pop-Location } }
  }
}
& $env:PYTHON "$d/summary.py" $d
```

To recompute only the checked-in log medians, run `python docs/profiler-evidence/harness/summary.py`. Log rows use demo days, open index (0 is cold), DOM marks in ms, server RSS MB, server peak MB and cumulative CPU seconds. Host rows use demo days, open index, first section ms, complete ms and longest frame gap ms. Run 4–7 repeats 10k with reversed order following a slower initial result. The desktop series ran while tests were running. Compare broad changes only.
