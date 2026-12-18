param([Parameter(Mandatory = $true)][string]$Directory)

# Render newly generated review documents without saving changes to the DOCX.
# Use a separate, hidden Word instance; never terminate other Word processes.
$ErrorActionPreference = 'Stop'
$reviewRoot = (Resolve-Path -LiteralPath $Directory).Path
$word = $null
try {
    $word = New-Object -ComObject Word.Application
    $word.Visible = $false
    $word.DisplayAlerts = 0
    $word.AutomationSecurity = 3
    foreach ($file in Get-ChildItem -LiteralPath $reviewRoot -Recurse -File -Filter '*.docx') {
        $document = $null
        try {
            $document = $word.Documents.Open($file.FullName, $false, $true, $false)
            $pdf = [IO.Path]::ChangeExtension($file.FullName, '.pdf')
            $document.ExportAsFixedFormat($pdf, 17)
            Write-Output "$($file.Name): $($document.ComputeStatistics(2)) page(s)"
        } finally {
            if ($document) {
                $document.Close(0)
                [Runtime.InteropServices.Marshal]::FinalReleaseComObject($document) | Out-Null
            }
        }
    }
} finally {
    if ($word) {
        $word.Quit(0)
        [Runtime.InteropServices.Marshal]::FinalReleaseComObject($word) | Out-Null
    }
}
