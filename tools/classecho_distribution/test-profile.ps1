# Inspect the actual staged WPF binaries in a process with no window, login or live endpoint.
param([string]$Binary, [string]$Scope, [string]$Version)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName PresentationFramework
$asm=[Reflection.Assembly]::LoadFrom($Binary)
if ($asm.GetName().Version.ToString() -ne "$Version.0") {throw 'Incorrect desktop version'}
function New-ProfileObject([string]$Name, [object[]]$Values) {
    $type=$asm.GetType("ClassEcho.$Name",$true)
    return [Activator]::CreateInstance($type, [Reflection.BindingFlags]'Instance,NonPublic,Public', $null, $Values, $null)
}
$app=New-ProfileObject 'EchoApp' @()
$theme=$asm.GetManifestResourceStream('Theme.xaml')
try {$app.Resources.MergedDictionaries.Add([Windows.Markup.XamlReader]::Load($theme))} finally {$theme.Dispose()}
$api=New-ProfileObject 'ClassroomApi' @('http://127.0.0.1:1')
$room=New-ProfileObject 'ClassroomWindow' @($api)
$flags=[Reflection.BindingFlags]'NonPublic,Instance'
$shared=$room.GetType().GetField('shared',$flags).GetValue($room)
if (!$shared.IsChecked -or ($shared.IsEnabled -ne ($Scope -eq 'personal'))) {throw 'Incorrect public device guard'}
$origin=$asm.GetType('ClassEcho.CompanionWire').GetMethod('AllowedOrigin',[Reflection.BindingFlags]'NonPublic,Static')
foreach ($id in 'ccioefcgkmdfnmjnnldgfkbichmmpacd',('a'*32)) {
    if ($origin.Invoke($null,@("chrome-extension://$id/"))) {throw 'Unexpected preview host origin'}
}
if ($Scope -eq 'campus') {
    $reply=[Collections.Generic.Dictionary[string,object]]::new()
    $reply.Add('public_device',$false)
    $reply.Add('token','synthetic')
    $rejected=$room.GetType().GetMethod('Accept',$flags).Invoke($room,@($reply))
    if (!$rejected.IsFaulted -or $rejected.Exception.InnerException -isnot [InvalidOperationException] -or
        $null -ne $room.GetType().GetProperty('session',$flags).GetValue($room,$null)) {throw 'Accepted a personal session'}
}
Write-Output "$Scope WPF login, device guard, extension allowlist OK"
