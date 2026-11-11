param(
    [ValidateSet("onedir", "onefile")]
    [string]$Mode = "onedir",
    [string]$OutputFolder = "dist",
    [string]$BuildFolder = "build",
    [string]$Name = "TCR_pMHC_Workbench"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = if ($env:CONDA_PREFIX) {
    Join-Path $env:CONDA_PREFIX "python.exe"
} elseif (Test-Path "D:\anaconda3\python.exe") {
    # Use the local Conda runtime when the shell was not activated.  The
    # system Python may have pywin32 but not the pywin32-ctypes pair that
    # PyInstaller needs on this machine.
    "D:\anaconda3\python.exe"
} else {
    "python"
}
$OutputRoot = Join-Path $Root $OutputFolder
$BuildRoot = Join-Path $Root $BuildFolder

# Runtime state belongs to the installed workbench, not to the source tree.
# Preserve it before PyInstaller removes the previous onedir output, then
# restore it after the static application files are copied.
$TargetRoot = Join-Path $OutputRoot $Name
$PreserveRoot = Join-Path $BuildRoot "$Name-preserved-runtime"
$ExistingInventory = Join-Path $TargetRoot "data\inventory"
$ExistingCache = Join-Path $TargetRoot "data\raw\literature_cache"
if (Test-Path $PreserveRoot) {
    Remove-Item -Recurse -Force $PreserveRoot
}
if (Test-Path $ExistingInventory) {
    New-Item -ItemType Directory -Force -Path $PreserveRoot | Out-Null
    # SQLite may create/remove -wal and -shm while the app is open.  Copy
    # each file only while it still exists so a transient sidecar does not
    # abort an otherwise valid build.
    foreach ($runtimeFile in @(Get-ChildItem -Path $ExistingInventory -Filter "gui_curation.sqlite*" -File -ErrorAction SilentlyContinue)) {
        if (Test-Path -LiteralPath $runtimeFile.FullName) {
            Copy-Item -LiteralPath $runtimeFile.FullName -Destination $PreserveRoot -Force -ErrorAction SilentlyContinue
        }
    }
}
if (Test-Path $ExistingCache) {
    $PreserveCache = Join-Path $PreserveRoot "literature_cache"
    Copy-Item -Recurse -Force $ExistingCache $PreserveCache
}

Push-Location $Root
try {
    & $Python -m PyInstaller --noconfirm --clean --windowed `
        "--$Mode" `
        --distpath $OutputRoot `
        --workpath $BuildRoot `
        --name $Name `
        --paths gui `
        --hidden-import agent_backend `
        --hidden-import agent_runtime `
        --hidden-import agent_tools `
        --hidden-import peptide_classifier `
        --hidden-import joblib `
        --hidden-import openai `
        --hidden-import pypdf `
        --hidden-import openpyxl `
        --hidden-import et_xmlfile `
        --exclude-module pandas `
        --exclude-module matplotlib `
        --exclude-module sklearn.externals.array_api_compat.cupy `
        --exclude-module sklearn.externals.array_api_compat.dask `
        --exclude-module sklearn.externals.array_api_compat.torch `
        --exclude-module cupy `
        --exclude-module torch `
        --exclude-module skimage `
        --exclude-module astropy `
        --exclude-module h5py `
        --exclude-module numba `
        --exclude-module fsspec `
        --exclude-module distributed `
        --exclude-module panel `
        --exclude-module plotly `
        --exclude-module altair `
        --exclude-module pytest `
        --exclude-module sphinx `
        --exclude-module docutils `
        --exclude-module IPython `
        --exclude-module jupyter `
        --exclude-module notebook `
        --exclude-module bokeh `
        --exclude-module dask `
        --exclude-module xarray `
        --exclude-module pyarrow `
        --exclude-module tables `
        --exclude-module sqlalchemy `
        --exclude-module statsmodels `
        desktop\tcr_pmhc_desktop.py

    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE"
    }

    $Target = Join-Path $OutputRoot $Name
    if ($Mode -eq "onedir") {
        Copy-Item -Recurse -Force (Join-Path $Root "data") (Join-Path $Target "data")
        Copy-Item -Recurse -Force (Join-Path $Root "gui") (Join-Path $Target "gui")
        Copy-Item -Recurse -Force (Join-Path $Root "skills") (Join-Path $Target "skills")
        $RuntimeInventory = Join-Path $Target "data\inventory"
        if (Test-Path $PreserveRoot) {
            foreach ($runtimeFile in @(Get-ChildItem -Path $PreserveRoot -Filter "gui_curation.sqlite*" -File -ErrorAction SilentlyContinue)) {
                if (Test-Path -LiteralPath $runtimeFile.FullName) {
                    Copy-Item -LiteralPath $runtimeFile.FullName -Destination $RuntimeInventory -Force -ErrorAction SilentlyContinue
                }
            }
            $PreservedCache = Join-Path $PreserveRoot "literature_cache"
            if (Test-Path $PreservedCache) {
                $TargetCache = Join-Path $Target "data\raw\literature_cache"
                New-Item -ItemType Directory -Force -Path $TargetCache | Out-Null
                # Copy the contents, not the directory itself, so repeated
                # builds never create literature_cache\literature_cache.
                Get-ChildItem -Path $PreservedCache -Force |
                    Copy-Item -Destination $TargetCache -Recurse -Force
            }
        }
    } else {
        $Target = Join-Path $OutputRoot "$Name.exe"
        # The executable still needs a writable, persistent data directory.
        # Keep it beside the one-file binary instead of relying on the
        # temporary PyInstaller extraction directory.
        Copy-Item -Recurse -Force (Join-Path $Root "data") (Join-Path $OutputRoot "data")
        Copy-Item -Recurse -Force (Join-Path $Root "skills") (Join-Path $OutputRoot "skills")
    }
    Write-Host "Built: $Target"
} finally {
    Pop-Location
}
