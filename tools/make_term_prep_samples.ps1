# v3.42 會前備詞：用真的 PowerPoint 產生測試用的議程與簡報（真 Office 寫出的 XML：文字常被拆成好幾段、
# 有拼字檢查標記、表格），放到 tests\_artifacts\term_prep\。tests\test_342.py 的 F 段有這些檔才跑。
# 內容全是虛構的名字與產品（不含任何真的會議資料）。需要本機裝有 Office；開的 Office 程式跑完就關掉。
# 執行：powershell -ExecutionPolicy Bypass -File tools\make_term_prep_samples.ps1
$ErrorActionPreference = "Stop"
$out = Join-Path $PSScriptRoot "..\tests\_artifacts\term_prep"
New-Item -ItemType Directory -Force $out | Out-Null
$out = (Resolve-Path $out).Path

$ppt = New-Object -ComObject PowerPoint.Application
try {
    $pres = $ppt.Presentations.Add([Microsoft.Office.Core.MsoTriState]::msoFalse)
    $s1 = $pres.Slides.Add(1, 1)  # ppLayoutTitle
    $s1.Shapes.Item(1).TextFrame.TextRange.Text = "Kestrel 2027 產品路線圖"
    $s1.Shapes.Item(2).TextFrame.TextRange.Text = "主講：陳大文協理 / Okonkwo Adeyemi"
    $s2 = $pres.Slides.Add(2, 2)  # ppLayoutText
    $s2.Shapes.Item(1).TextFrame.TextRange.Text = "Agenda"
    $s2.Shapes.Item(2).TextFrame.TextRange.Text = "NXT-220 EVT 進度`rLumivox 與 Zephyra 感測器整合`rZPH330UV2 量產時程（DVT 延後兩週）`r請林美華負責 RMA 流程"
    $s2.NotesPage.Shapes.Placeholders.Item(2).TextFrame.TextRange.Text = "Remind Ignatius Wexford about the SmartHub demo."
    $pres.SaveAs((Join-Path $out "roadmap.pptx"), 24)  # ppSaveAsOpenXMLPresentation
    $pres.Close()
} finally {
    $ppt.Quit()
    [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($ppt)
}

# Word 的部分拿掉了：在這台電腦上 Word 自動化開新文件後卡住不動（2026-12-09，可能是首次使用的對話框），
# .docx 由 test_342 自己組（跟 Word 一樣的 document.xml 結構）。
Get-ChildItem $out | Select-Object Name, Length
