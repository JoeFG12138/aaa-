param(
    [string]$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")),
    [string]$Python = "python"
)

Set-Location $ProjectRoot
& $Python -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name TCR_pMHC_Workbench `
    --distpath . `
    --workpath tmp\pyinstaller-lite-build `
    --specpath tmp `
    gui\tcr_pmhc_lite_launcher.py
if ($LASTEXITCODE -ne 0) {
    throw "EXE build failed with exit code $LASTEXITCODE"
}
Write-Host "Built $ProjectRoot\TCR_pMHC_Workbench.exe"
