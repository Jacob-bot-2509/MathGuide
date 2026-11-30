# 图解链路一键验收(ASCII-only:避免 PowerShell 编码问题)
#
# 用法(仓库根目录):
#   powershell -ExecutionPolicy Bypass -File scripts\verify_all.ps1
#   ... -WithBrowser            # 追加真实浏览器核验(需先 cd frontend; npm run dev -- --port 5199)
#   ... -WithGate               # 追加全量发布门(75x5 次真实模型调用,会消耗额度)
#   ... -WithLLM                # 追加 LLM 连通性/容灾自检(每个已配角色一次真实调用)
#
# 每个步骤都会打印原始输出;最后一张表给出 PASS/FAIL,任一失败则退出码 1。

param(
    [switch]$WithBrowser,
    [switch]$WithGate,
    [switch]$WithLLM,
    [int]$BrowserPort = 5199,
    [int]$ExpectRound2 = 72,
    [int]$ExpectRound3 = 75,
    [int]$ExpectGeogebra = 18,
    [int]$ExpectDataplot = 11,
    [int]$ExpectPixelFailure = 0
)

$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root 'backend'
$frontend = Join-Path $root 'frontend'
$py = Join-Path $root '.venv\Scripts\python.exe'
$rows = @()

function Add-Row([string]$step, [bool]$ok, [string]$note) {
    $script:rows += [pscustomobject]@{ Step = $step; Ok = $ok; Note = $note }
    $mark = if ($ok) { 'PASS' } else { 'FAIL' }
    Write-Host ("[{0}] {1} {2}" -f $mark, $step, $note) -ForegroundColor $(if ($ok) { 'Green' } else { 'Red' })
}

function Run-Exit([string]$step, [scriptblock]$body) {
    Write-Host "`n=== $step ===" -ForegroundColor Cyan
    & $body
    Add-Row $step ($LASTEXITCODE -eq 0) ("exit=" + $LASTEXITCODE)
}

function Run-Expect([string]$step, [scriptblock]$body, [string]$pattern) {
    Write-Host "`n=== $step ===" -ForegroundColor Cyan
    $out = (& $body 2>&1 | Out-String)
    Write-Host $out.TrimEnd()
    Add-Row $step ($out -match $pattern) ($pattern)
}

# 1) 后端全量
Run-Exit 'backend pytest' { Push-Location $backend; & $py -m pytest tests -q; Pop-Location }

# 2) 前端类型检查 + 全量单测
Run-Exit 'frontend vue-tsc' { Push-Location $frontend; & (Join-Path $frontend 'node_modules\.bin\vue-tsc.cmd') --noEmit; Pop-Location }
Run-Exit 'frontend vitest' { Push-Location $frontend; & node (Join-Path $frontend 'node_modules\vitest\vitest.mjs') run; Pop-Location }

# 3) GeoGebra 命令回归(被拒必须为 0;工具在被拒>0 时退出码非 0)
Run-Exit 'geo regression' { Push-Location $backend; & $py tools\_check_geo_regression.py; Pop-Location }

# 4) 冻结基线(数字不许变;用 ASCII 数字断言,避免子进程输出编码差异)
Run-Expect 'reverify round2 (frozen)' { Push-Location $backend; & $py tools\eval_diagram_capability.py --reverify ..\docs\reports\diagram-capability\round2; Pop-Location } ($ExpectRound2.ToString() + "/75")
Run-Expect 'reverify round3/full' { Push-Location $backend; & $py tools\eval_diagram_capability.py --reverify ..\docs\reports\diagram-capability\round3\full; Pop-Location } ($ExpectRound3.ToString() + "/75")
Run-Expect 'reverify round3/geogebra' { Push-Location $backend; & $py tools\eval_diagram_capability.py --reverify ..\docs\reports\diagram-capability\round3\geogebra; Pop-Location } ($ExpectGeogebra.ToString() + "/18")
Run-Expect 'suite dataplot' { Push-Location $backend; & $py tools\eval_diagram_capability.py --suite dataplot; Pop-Location } ($ExpectDataplot.ToString() + "/11")

# 5) WebGL 逐像素金标(0 像素变化;输出形如 "失败 0/4")
Run-Expect 'pixel golden' { Push-Location $backend; & $py tools\pixel_golden.py; Pop-Location } ("/" + 4)

# 6) 可选:真实浏览器(Applet + SVG 抽稀 + WebGL 截图)
if ($WithBrowser) {
    Write-Host "`n(提示) 浏览器核验需要 dev server: cd frontend; npm run dev -- --port $BrowserPort" -ForegroundColor Yellow
    Run-Exit 'browser --check all' {
        Push-Location $backend
        & $py tools\browser_diagram_checks.py --check all --port $BrowserPort --out ..\docs\reports\diagram-capability\round6\audit-verify
        Pop-Location
    }
} else {
    Add-Row 'browser --check all' $true 'skipped (use -WithBrowser)'
}

# 7) 可选:LLM 连通/容灾自检(打坏主用,看 backup/backup2 是否接管)
if ($WithLLM) {
    Run-Expect 'llm connectivity + failover' {
        Push-Location $backend
        & $py tools\check_llm.py --failover
        Pop-Location
    } '全部通过'
} else {
    Add-Row 'llm connectivity + failover' $true 'skipped (use -WithLLM)'
}

# 8) 可选:全量发布门(消耗模型额度)
if ($WithGate) {
    Run-Expect 'release gate (75x5)' {
        Push-Location $backend
        & $py tools\diagram_release_gate.py --tier 1,2,3,4,5,6,7 --repeat 5 --out ..\docs\reports\diagram-capability\round6\gate-verify --baseline ..\docs\reports\diagram-capability\baselines\final14.json
        Pop-Location
    } '硬伤总数 0'
} else {
    Add-Row 'release gate (75x5)' $true 'skipped (use -WithGate)'
}

Write-Host "`n=== 汇总 ===" -ForegroundColor Cyan
$rows | Format-Table -AutoSize | Out-String | Write-Host
$failed = @($rows | Where-Object { -not $_.Ok })
if ($failed.Count -gt 0) {
    Write-Host ("失败 " + $failed.Count + " 项") -ForegroundColor Red
    exit 1
}
Write-Host '全部通过' -ForegroundColor Green
exit 0
