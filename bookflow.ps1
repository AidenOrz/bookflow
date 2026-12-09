param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$CliArgs
)

$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$Candidates = @(
    "E:\ocr-venv\Scripts\python.exe",
    (Join-Path $RepoRoot ".venv\Scripts\python.exe"),
    (Join-Path $RepoRoot "venv\Scripts\python.exe")
)

$Py = $null
foreach ($cand in $Candidates) {
    try {
        if (Test-Path -LiteralPath $cand -PathType Leaf -ErrorAction Stop) {
            $Py = $cand
            break
        }
    } catch {
        continue
    }
}
if (-not $Py) {
    $Py = "python"
}

$RunArgs = if ($CliArgs -and $CliArgs.Count -gt 0) { $CliArgs } else { @("ui") }
& $Py -X utf8 (Join-Path $RepoRoot "bookflow.py") @RunArgs
exit $LASTEXITCODE
