# PowerShell 7 on Windows. Use only a reviewed, pinned checkout (Add-Type runs upstream code).
param([Parameter(Mandatory)][string]$Repo,[Parameter(Mandatory)][string]$Out)
$ErrorActionPreference = 'Stop'
$src = (Resolve-Path -LiteralPath $Repo).Path
$rev = git -C $src rev-parse HEAD
if ($rev -ne '8e6c6bf09de5415bbaf8fa941375e05e5718e249') {throw 'Unexpected ChipsandCheese/Microbenchmarks revision'}
if (git -C $src status --porcelain -- AsmGen LICENSE) {throw 'Use an unmodified checkout'}
$cs = (Get-ChildItem "$src/AsmGen" -Filter '*.cs') + (Get-ChildItem "$src/AsmGen/tests" -Filter '*.cs')
Add-Type -Path $cs.FullName -IgnoreWarnings -WarningAction SilentlyContinue
$test = [AsmGen.BranchHistoryTest]::new()
$program = $test.GetType().Assembly.GetType('AsmGen.Program')
$data = "$src/AsmGen/DataFiles"
$program.GetField('DataFilesDir').SetValue($null,$data)
# Select only branchhist. Keep the class defaults, upstream C blocks, common setup and loop.
$c = [Text.StringBuilder]::new()
foreach ($header in 'stdio.h','stdint.h','sys/time.h','stdlib.h','string.h','time.h') {
    [void]$c.AppendLine("#include <$header>")
}
[void]$c.AppendLine('#pragma GCC diagnostic ignored "-Wattributes"')
[void]$c.AppendLine([IO.File]::ReadAllText("$data/CommonFunctions.c"))
$test.GenerateExternLines($c)
$init = $program.GetMethod('AddCommonInitCode',[Reflection.BindingFlags]'NonPublic,Static')
$list = [Activator]::CreateInstance($init.GetParameters()[1].ParameterType)
$list.Add($test)
$init.Invoke($null,[object[]]@($c,$list))
[void]$c.AppendLine("  struct timeval startTv, endTv;`n  struct timezone startTz, endTz;")
$test.GenerateTestBlock($c)
[void]$c.AppendLine('  free(A); free(B); free(fpArr); return 0; }')
$a = [Text.StringBuilder]::new()
[void]$a.AppendLine(".arch armv8-a`n.text")
$test.GenerateAsmGlobalLines($a)
$test.GenerateArmAsm($a)
$dst = (New-Item -ItemType Directory -Path $Out).FullName
[IO.File]::WriteAllText("$dst/branchhist.c",$c.ToString().Replace([string][char]13,''))
[IO.File]::WriteAllText("$dst/branchhist.s",$a.ToString().Replace([string][char]13,''))
Copy-Item -LiteralPath "$src/LICENSE" -Destination "$dst/LICENSE"
Set-Content -Encoding ascii "$dst/upstream.txt" "ChipsandCheese/Microbenchmarks $rev AsmGen BranchHistoryTest AArch64"
Get-FileHash "$dst/branchhist.c","$dst/branchhist.s"
