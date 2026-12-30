# Validate the exact public download for a numbered build or an isolated update channel.
param(
    [Parameter(Mandatory)][string] $Executable,
    [Parameter(Mandatory)][ValidatePattern('^(latest|build-[0-9]+|test-updater-0\.0\.1)$')][string] $Tag
)
$ErrorActionPreference = 'Stop'
$expected = (Get-FileHash -LiteralPath $Executable -Algorithm SHA256).Hash
$url = "https://github.com/$env:GITHUB_REPOSITORY/releases/download/$Tag/FontStudio.exe"
$out = Join-Path $env:RUNNER_TEMP ("fontstudio-download-" + [guid]::NewGuid().ToString('N') + '.exe')
try {
    for ($attempt = 1; $attempt -le 8; $attempt++) {
        curl.exe --proto '=https' --proto-redir '=https' --fail --silent --show-error --location --max-time 60 --output $out $url
        if ($LASTEXITCODE -eq 0) {
            $actual = (Get-FileHash -LiteralPath $out -Algorithm SHA256).Hash
            if ($actual -eq $expected) {
                Write-Host "DOWNLOAD $Tag $actual"
                return
            }
        }
        Start-Sleep -Seconds 4
    }
    throw "The public download for $Tag did not match the tested EXE (expected SHA256 $expected)."
} finally {
    Remove-Item -LiteralPath $out -ErrorAction SilentlyContinue
}
