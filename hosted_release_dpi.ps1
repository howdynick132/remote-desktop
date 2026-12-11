param([ValidateSet('change','restore')][string]$Operation, [string]$ReceiptPath)
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_OS -ne 'Windows') {
    throw 'Use only a disposable hosted Windows runner'
}
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
Start-Process 'ms-settings:display'
$root=[Windows.Automation.AutomationElement]::RootElement
$tree=[Windows.Automation.TreeScope]::Descendants
$top=[Windows.Automation.TreeScope]::Children
$windowCondition=[Windows.Automation.PropertyCondition]::new(
    [Windows.Automation.AutomationElement]::NameProperty,'Settings')
$comboCondition=[Windows.Automation.PropertyCondition]::new(
    [Windows.Automation.AutomationElement]::ControlTypeProperty,[Windows.Automation.ControlType]::ComboBox)
$listCondition=[Windows.Automation.PropertyCondition]::new(
    [Windows.Automation.AutomationElement]::ControlTypeProperty,[Windows.Automation.ControlType]::ListItem)
$deadline=[Datetime]::UtcNow.AddSeconds(10)
$settings=$null
$scale=$null
do {
    $settings=$root.FindFirst($top,$windowCondition)
    if ($settings) {
        $candidateCombos=@($settings.FindAll($tree,$comboCondition) | Where-Object {
            $_.Current.IsEnabled -and
            ($_.Current.AutomationId -match 'Display.*Scal' -or
             $_.Current.Name -match '^(Scale($|[:,])|Change the size of text, apps, and other items)')
        })
        if ($candidateCombos.Count -eq 1) { $scale=$candidateCombos[0];break }
    }
    Start-Sleep -Milliseconds 250
} while ([Datetime]::UtcNow -lt $deadline)
if (!$scale) {
    @{available=$false;reason='A unique enabled display-scale ComboBox was unavailable'} | ConvertTo-Json -Compress
    exit 0
}
try {
    $selection=$scale.GetCurrentPattern([Windows.Automation.SelectionPattern]::Pattern)
    $selected=@($selection.Current.GetSelection())
    if ($selected.Count -ne 1 -or $selected[0].Current.Name -notmatch '^(100|125|150|175|200|225)%') {
        @{available=$false;reason='Could not read the selected scale percentage'} | ConvertTo-Json -Compress
        exit 0
    }
    $before=[int]$Matches[1]
    if ($Operation -eq 'restore') {
        $wanted=[int](Get-Content -LiteralPath $ReceiptPath -Raw)
    } else {
        $wanted=if ($before -eq 100){125}else{100}
        Set-Content -LiteralPath $ReceiptPath -Value $before -Encoding ASCII
    }
    if ($wanted -ne $before) {
        $expanded=$scale.GetCurrentPattern([Windows.Automation.ExpandCollapsePattern]::Pattern)
        $expanded.Expand()
        $match=@($scale.FindAll($tree,$listCondition) | Where-Object {
            $_.Current.Name -match "^$wanted%(?: |$)"
        })
        if ($match.Count -ne 1) {
            $expanded.Collapse()
            @{available=$false;reason='The standard alternate scale option was unavailable'} | ConvertTo-Json -Compress
            exit 0
        }
        $match[0].GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Select()
    }
    @{available=$true;before=$before;requested=$wanted} | ConvertTo-Json -Compress
} finally {
    $pattern=$null
    if ($settings.TryGetCurrentPattern([Windows.Automation.WindowPattern]::Pattern,[ref]$pattern)) {
        $pattern.Close()
    }
}
