<#
.SYNOPSIS
Speak the synthetic dictation fixture with built-in Windows voices.

.DESCRIPTION
Writes one mono 16 kHz 16-bit WAV per phrase in dictation-phrases.json, plus a
schema-1 evaluation manifest (manifest.json) and an inputs.json list for
Measure-DictationEfficiency.py. Nothing is downloaded. Output stays outside Git.

.EXAMPLE
pwsh -File .\Make-DictationSamples.ps1 -Output D:\eval\dictation
#>
param(
    [Parameter(Mandatory = $true)][string]$Output,
    [string]$Phrases = (Join-Path $PSScriptRoot 'dictation-phrases.json')
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
New-Item -ItemType Directory -Force -Path $Output | Out-Null
$fixture = Get-Content -Raw -Encoding UTF8 $Phrases | ConvertFrom-Json
$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
    [System.Speech.AudioFormat.AudioChannel]::Mono)
$cases = @()
$total = 0.0
$inputs = @()
foreach ($phrase in $fixture.phrases) {
    $voice = "Microsoft $($phrase.voice) Desktop"
    $path = Join-Path $Output "$($phrase.id).wav"
    $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
    try {
        $synth.SelectVoice($voice)
        $synth.SetOutputToWaveFile($path, $format)
        $prompt = New-Object System.Speech.Synthesis.PromptBuilder
        $parts = $phrase.text -split '\|'
        for ($i = 0; $i -lt $parts.Count; $i++) {
            if ($i -gt 0) { $prompt.AppendBreak([TimeSpan]::FromMilliseconds(900)) }
            if ($parts[$i].Trim()) { $prompt.AppendText($parts[$i].Trim()) }
        }
        $synth.Speak($prompt)
    } finally {
        $synth.Dispose()
    }
    $file = Get-Item $path
    $reader = New-Object System.IO.BinaryReader([IO.File]::OpenRead($path))
    try {
        # Walk the RIFF chunks to the PCM data, rather than assume a 44-byte header.
        $reader.BaseStream.Position = 12
        $seconds = $null
        while ($reader.BaseStream.Position -lt $reader.BaseStream.Length) {
            $id = [Text.Encoding]::ASCII.GetString($reader.ReadBytes(4))
            $size = $reader.ReadUInt32()
            if ($id -eq 'data') { $seconds = $size / 32000; break }
            $reader.BaseStream.Position += $size + ($size % 2)
        }
    } finally {
        $reader.Dispose()
    }
    if ($null -eq $seconds) { throw "No PCM data in $path" }
    $total += $seconds
    $reference = (($phrase.text -replace '\|', ' ') -replace '\s+', ' ').Trim()
    $cases += [ordered]@{
        id = $phrase.id
        audio_url = ([Uri]$file.FullName).AbsoluteUri
        audio_sha256 = (Get-FileHash -Algorithm SHA256 $path).Hash.ToLowerInvariant()
        expected_size_bytes = $file.Length
        license = 'Synthetic speech generated locally from project-authored text'
        official_source = 'host-validation/dictation-phrases.json'
        reference_text = $reference
        reference_provenance = "Text spoken by Windows voice $voice"
        audio_seconds = [Math]::Round($seconds, 3)
    }
    $inputs += [ordered]@{ id = $phrase.id; audio = $file.FullName; text = $reference }
}
$manifest = [ordered]@{ schema_version = 1; name = $fixture.name; cases = $cases }
$utf8 = New-Object System.Text.UTF8Encoding($false)  # No byte order mark, for Python readers.
[IO.File]::WriteAllText((Join-Path $Output 'manifest.json'), ($manifest | ConvertTo-Json -Depth 5), $utf8)
[IO.File]::WriteAllText((Join-Path $Output 'inputs.json'), (ConvertTo-Json -InputObject $inputs -Depth 3), $utf8)
Write-Output "Wrote $($cases.Count) clips, $([Math]::Round($total, 1)) s, to $Output"
