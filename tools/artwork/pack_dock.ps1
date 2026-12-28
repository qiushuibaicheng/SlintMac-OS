# Rebuild: pwsh -NoProfile -File .\tools\artwork\pack_dock.ps1
# Verify without writing: pwsh -NoProfile -File .\tools\artwork\pack_dock.ps1 -Check
# Firmware format: top-down RGBA8 with straight alpha, no padding or header.
[CmdletBinding()]
param([switch]$Check)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

$ui = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../../ui')).Path
$assets = Join-Path $ui 'assets'
$output = Join-Path $assets 'dock.rgba'
$order = 'home', 'apps', 'video', 'douyin', 'music', 'focus', 'inbox', 'activity', 'settings'
$shell = [IO.File]::ReadAllText((Join-Path $ui 'shell.slint'))
$icons = [regex]::Match($shell, '(?s)\bicons\s*:\s*\[(.*?)\]\s*;').Groups[1].Value
$names = [regex]::Matches($icons, '@image-url\("assets/([^"]+)\.png"\)') |
    ForEach-Object { $_.Groups[1].Value }
if (($names -join ',') -cne ($order -join ',')) {
    throw 'Dock icon order changed. Update the firmware layout and this packer together.'
}

$data = [byte[]]::new(4 * (8 * 224 * 224 + 192 * 192))
$offset = 0
foreach ($name in $order) {
    $side = if ($name -eq 'music') { 192 } else { 224 }
    $image = [System.Drawing.Bitmap]::new((Join-Path $assets "$name.png"))
    try {
        if ($image.Width -ne $side -or $image.Height -ne $side) {
            throw "$name.png must be ${side}x${side}, got $($image.Width)x$($image.Height)."
        }
        Write-Verbose ("{0,-9} {1}x{1} offset={2}" -f $name, $side, $offset)
        # GetPixel exposes unassociated channels regardless of native byte order.
        for ($y = 0; $y -lt $side; $y++) {
            for ($x = 0; $x -lt $side; $x++) {
                $pixel = $image.GetPixel($x, $y)
                $data[$offset]     = $pixel.R
                $data[$offset + 1] = $pixel.G
                $data[$offset + 2] = $pixel.B
                $data[$offset + 3] = $pixel.A
                $offset += 4
            }
        }
    } finally {
        $image.Dispose()
    }
}
if ($offset -ne $data.Length) { throw 'Unexpected Dock resource length.' }
if (-not $Check) { [IO.File]::WriteAllBytes($output, $data) }
if (-not [Linq.Enumerable]::SequenceEqual([IO.File]::ReadAllBytes($output), $data)) {
    throw 'dock.rgba differs from the source icons. Run pack_dock.ps1 to rebuild it.'
}
Write-Output "Verified dock.rgba ($offset bytes, $($order.Count) icons)."
