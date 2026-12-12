[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$SourceDocx,
    [Parameter(Mandatory)][string]$OutputPdf,
    [Parameter(Mandatory)][string]$ReceiptPath,
    [string]$TocHelperPath,
    [string]$OutputDocx
)
$ErrorActionPreference = 'Stop'
$source = (Resolve-Path -LiteralPath $SourceDocx).Path
$pdf = [IO.Path]::GetFullPath($OutputPdf)
$receipt = [IO.Path]::GetFullPath($ReceiptPath)
$outDocx = if ($OutputDocx) { [IO.Path]::GetFullPath($OutputDocx) } else { $null }
if ($source -eq $pdf -or $source -eq $receipt -or $pdf -eq $receipt -or (Test-Path -LiteralPath $pdf) -or (Test-Path -LiteralPath $receipt)) {
    throw 'Use distinct source/output/receipt paths; existing outputs are never overwritten.'
}
if ($outDocx -and ($outDocx -eq $source -or $outDocx -eq $pdf -or $outDocx -eq $receipt -or (Test-Path -LiteralPath $outDocx))) {
    throw 'Use distinct source/output/receipt paths; existing outputs are never overwritten.'
}
$sourceDigest = 'sha256:' + (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash.ToLowerInvariant()
$archive = [IO.Compression.ZipFile]::OpenRead($source)
try {
    $reader = [IO.StreamReader]::new($archive.GetEntry('word/document.xml').Open())
    try { [xml]$xml = $reader.ReadToEnd() } finally { $reader.Dispose() }
    $ns = [Xml.XmlNamespaceManager]::new($xml.NameTable)
    $ns.AddNamespace('w', 'http://schemas.openxmlformats.org/wordprocessingml/2006/main')
    $parts = @($xml.SelectNodes('//w:sectPr', $ns) | ForEach-Object { $_.GetAttribute('part', 'urn:research-loom:publication') })
    $requiresTocHelper = $null -ne $xml.SelectSingleNode('//w:bookmarkStart[@w:name="AUTO_APPENDIX"]', $ns)
    if ($requiresTocHelper) {
        $reader = [IO.StreamReader]::new($archive.GetEntry('customXml/formal-report.xml').Open())
        try { [xml]$meta = $reader.ReadToEnd() } finally { $reader.Dispose() }
        $helperDigest = ($meta.DocumentElement.InnerText | ConvertFrom-Json).word_toc_helper_sha256
    }
} finally { $archive.Dispose() }
if ($parts.Count -lt 12 -or @($parts | Where-Object { -not $_ }).Count) {
    throw 'Source is not a managed formal Publication DOCX.'
}
if ($requiresTocHelper) {
    if (-not $TocHelperPath) { throw 'This DOCX requires its pinned Word TOC helper; export Word tools and pass -TocHelperPath.' }
    $helper = (Resolve-Path -LiteralPath $TocHelperPath).Path
    if ((Get-FileHash -LiteralPath $helper -Algorithm SHA256).Hash.ToLowerInvariant() -ne $helperDigest) {
        throw 'Word TOC helper digest does not match the source DOCX.'
    }
    $trustedHelper = Join-Path $PSScriptRoot 'appendix_toc_word_helper.ps1'
    if ((Get-FileHash -LiteralPath $trustedHelper -Algorithm SHA256).Hash.ToLowerInvariant() -ne $helperDigest) {
        throw 'Word TOC helper is not an application-trusted implementation.'
    }
    # Only execute shipped application code, never the caller-supplied file.
    . $trustedHelper
}
$word = New-Object -ComObject Word.Application
$word.Visible = $false
$word.DisplayAlerts = 0
try {
    $document = $word.Documents.Open($source, $false, $true)
    try {
        if ($document.Sections.Count -ne $parts.Count) { throw 'Word changed the formal section structure.' }
        $null = $document.Fields.Update()
        foreach ($toc in $document.TablesOfContents) { $toc.Update() }
        foreach ($story in $document.StoryRanges) {
            $range = $story
            while ($null -ne $range) {
                $null = $range.Fields.Update()
                $range = $range.NextStoryRange
            }
        }
        foreach ($toc in $document.TablesOfContents) { $toc.Update() }
        $document.Repaginate()
        $bodyIndex = [Array]::IndexOf($parts, 'body') + 1
        if ($parts[$bodyIndex - 2] -eq 'contents') {
            $lastContents = $document.Sections.Item($bodyIndex - 1).Range.Duplicate
            $null = $lastContents.MoveEnd(1, -1)
            $lastContents.Collapse(0)
            if ($lastContents.Information(3) % 2) {
                # M has no introduction whose oddPage break could supply the
                # mandatory blank reverse after an odd-length contents part.
                $lastContents.InsertBefore("`f `r")
                $document.Repaginate()
            }
        }
        $first = $document.Sections.Item($bodyIndex).Range.Duplicate
        $first.Collapse(1)
        if ($first.Information(3) % 2) {
            # Physical parity cannot use an evenPage break: Word would change
            # restarted logical page 1 to 2. Pad only the preceding section.
            $padding = $document.Sections.Item($bodyIndex - 1).Range.Duplicate
            $null = $padding.MoveEnd(1, -1)
            $padding.Collapse(0)
            $padding.InsertBefore("`f `r")
        }
        foreach ($toc in $document.TablesOfContents) { $toc.UpdatePageNumbers() }
        $document.Repaginate()
        for ($attempt = 0; $attempt -lt 3; $attempt++) {
            for ($i = 0; $i -lt $parts.Count; $i++) {
                $null = $document.Bookmarks.Add(('RL_' + $parts[$i]), $document.Sections.Item($i + 1).Range)
            }
            # Exporting bookmarks materializes Word's final print pagination.
            # The only overwritten PDF is this invocation's own first export.
            if ($requiresTocHelper) { $tocStats = Invoke-TocAppendixPrefixOnDocument -Document $document -UpdateNativeTocs }
            $document.ExportAsFixedFormat($pdf, 17, $false, 0, 0, 1, 1, 0, $true, $true, 2)
            $ranges = @{}
            for ($i = 0; $i -lt $parts.Count; $i++) {
                $section = $document.Sections.Item($i + 1)
                $first = $section.Range.Duplicate
                $first.Collapse(1)
                $last = $section.Range.Duplicate
                $null = $last.MoveEnd(1, -1)
                $last.Collapse(0)
                $ranges[$parts[$i]] = @($first.Information(3), $last.Information(3))
            }
            if (-not ($ranges['body'][0] % 2)) { break }
            if ($attempt -lt 2) {
                $padding = $document.Sections.Item($bodyIndex - 1).Range.Duplicate
                $null = $padding.MoveEnd(1, -1)
                $padding.Collapse(0)
                $padding.InsertBefore("`f `r")
                foreach ($toc in $document.TablesOfContents) { $toc.UpdatePageNumbers() }
                $document.Repaginate()
            }
        }
        if ($ranges['body'][0] % 2) { throw 'Body still does not open on a left physical page.' }
        $wordVersion = $word.Version
        if ($outDocx) {
            # 提出用DOCXへ保存する前に、頁計測用の一時RL_*ブックマークを除去する
            foreach ($part in $parts) {
                $bmName = 'RL_' + $part
                if ($document.Bookmarks.Exists($bmName)) {
                    $document.Bookmarks.Item($bmName).Delete()
                }
            }
            $outDocxDir = Split-Path -Parent $outDocx
            if ($outDocxDir -and -not (Test-Path -LiteralPath $outDocxDir)) {
                $null = New-Item -ItemType Directory -Force -Path $outDocxDir
            }
            $document.SaveAs2([ref]$outDocx, [ref]16)
        }
    } finally { $document.Close(0) }
} finally { $word.Quit() }
$pdfDigest = 'sha256:' + (Get-FileHash -LiteralPath $pdf -Algorithm SHA256).Hash.ToLowerInvariant()
$hostReceipt = @{source_docx_digest=$sourceDigest; pdf_digest=$pdfDigest; software='Microsoft Word'; software_version=$wordVersion; fields_updated=$true; page_ranges=$ranges}
if ($outDocx) {
    $hostReceipt.output_docx_digest = 'sha256:' + (Get-FileHash -LiteralPath $outDocx -Algorithm SHA256).Hash.ToLowerInvariant()
}
if ($requiresTocHelper) { $hostReceipt.appendix_toc = $tocStats; $hostReceipt.toc_helper_sha256 = $helperDigest }
$hostReceipt | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $receipt -Encoding utf8
if (('sha256:' + (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash.ToLowerInvariant()) -ne $sourceDigest) {
    throw 'Source DOCX changed during rendering.'
}
if ($outDocx) { Write-Output "Rendered DOCX: $outDocx" }
Write-Output "Rendered PDF: $pdf"
Write-Output "Host receipt: $receipt"
