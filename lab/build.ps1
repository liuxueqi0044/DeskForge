$ErrorActionPreference = 'Stop'
$fx = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$refs = 'WindowsBase','PresentationCore','PresentationFramework','UIAutomationTypes' | ForEach-Object { '/r:' + (Join-Path $fx "WPF\$_.dll") }
$bin = Join-Path $PSScriptRoot '..\bin'
New-Item -ItemType Directory -Force -Path $bin | Out-Null
& (Join-Path $fx 'csc.exe') /nologo /target:exe /r:System.Xaml.dll /codepage:65001 /platform:x64 /optimize+ "/out:$bin\DeskForgeLab.exe" $refs (Join-Path $PSScriptRoot 'DeskForgeLab.cs')
if ($LASTEXITCODE -ne 0) { throw 'WPF build failed' }

