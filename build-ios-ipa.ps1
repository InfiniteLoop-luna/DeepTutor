[CmdletBinding()]
param([switch]$Check, [switch]$ExportBank, [string]$BankDb = $env:DEEPTUTOR_BANK_DB)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$mobile = Join-Path $PSScriptRoot 'apps\mobile'
$linkFile = Join-Path $mobile 'ios-build.local.json'
$launchDirectory = (Get-Location).Path

function Get-DeepTutorBankPath {
    param([string]$Requested)
    if ($Requested) {
        if (-not [IO.Path]::IsPathRooted($Requested)) { $Requested = Join-Path $launchDirectory $Requested }
        if (-not (Test-Path -LiteralPath $Requested -PathType Leaf)) { throw "找不到指定的题库数据库 $Requested" }
        return (Get-Item -LiteralPath $Requested).FullName
    }
    if ($env:DEEPTUTOR_HOME) {
        $candidate = Join-Path $env:DEEPTUTOR_HOME 'data\user\chat_history.db'
    } else {
        $candidate = Join-Path (Split-Path -Parent $PSScriptRoot) 'deeptutor-native\data\user\chat_history.db'
    }
    if (Test-Path -LiteralPath $candidate -PathType Leaf) { return (Get-Item -LiteralPath $candidate).FullName }
}

function Invoke-DeepTutorEas {
    param([string[]]$EasArguments)
    & npx.cmd --yes "eas-cli@$easVersion" @EasArguments
    if ($LASTEXITCODE -ne 0) {
        if ($EasArguments[0] -eq 'build') {
            Write-Host '若显示 Build failed，请打开上方 See logs 链接，展开第一个失败步骤。Submission details 只显示提交结果。' -ForegroundColor Yellow
        }
        throw "EAS $($EasArguments[0]) 执行失败，退出码 $LASTEXITCODE。请查看上方提示。"
    }
}

function Start-DeepTutorIosBuild {
    $version = (Get-Content 'package.json' -Raw -Encoding UTF8 | ConvertFrom-Json).version
    $easVersion = (Get-Content 'eas.json' -Raw -Encoding UTF8 | ConvertFrom-Json).cli.version
    Write-Host "DeepTutor iPhone v$version  |  Windows 云端打包向导" -ForegroundColor Cyan
    $choice = '4'
    if ($ExportBank -and $Check) { throw '请分别运行 -Check 和 -ExportBank。' }
    if ($ExportBank) { $choice = '5' }
    elseif (-not $Check) {
        Write-Host '云端打包使用 Expo EAS 和 Apple 开发者计划账号。首次使用按提示登录并配置签名。'
        Write-Host '  [1] Ad Hoc 直装包，可先扫码登记 iPhone'
        Write-Host '  [2] TestFlight，云端编译并自动提交给 Apple（默认）' -ForegroundColor Green
        Write-Host '  [3] 重试提交最近成功的 iOS 商店构建，不重新编译'
        Write-Host '  [4] 仅本地检查，构建页面并检查 iOS 工程，不上传'
        Write-Host '  [5] 仅导出本机离线题库，含个人 AI 解析与错因诊断，不上传'
        Write-Host '  [6] 局域网同步到 iPhone，扫码配对并增量下载，不打包' -ForegroundColor Cyan
        Write-Host '  [0] 退出'
        $choice = (Read-Host '请选择，直接回车选 2').Trim()
        if ($choice -eq '') { $choice = '2' }
        if ($choice -eq '0') { return }
        if ($choice -notin '1','2','3','4','5','6') { throw '选项无效，已停止。' }
    }

    if (-not (Get-Command node.exe -ErrorAction SilentlyContinue) -or
        -not (Get-Command npm.cmd -ErrorAction SilentlyContinue) -or
        [version](& node.exe -p 'process.versions.node') -lt [version]'22.13.0') {
        throw '请先安装 Node.js 22.13 或更高版本（含 npm），然后重新打开终端。'
    }
    $linked = Test-Path -LiteralPath $linkFile -PathType Leaf
    $bundle = ''
    if ($choice -eq '3' -and -not $linked) {
        throw '这台电脑还没有关联 DeepTutor 的 EAS 项目。请先选 2，或从原电脑恢复 apps\mobile\ios-build.local.json。'
    }
    if (-not $linked -and $choice -in '1','2') {
        Write-Host '首次打包请使用自己团队的唯一 Bundle ID，已有 App 时必须与 App Store Connect 一致。'
        $bundle = (Read-Host 'Bundle ID（回车使用 Xcode 工程里的标识符）').Trim()
    }
    $database = $null
    if ($choice -ne '3') {
        $database = Get-DeepTutorBankPath $BankDb
        if ($choice -in '5','6' -and -not $database) {
            if ($ExportBank) { throw '请用 -BankDb 指定工作区的 chat_history.db 路径。' }
            $database = Get-DeepTutorBankPath ((Read-Host '请输入工作区的 chat_history.db 完整路径').Trim().Trim('"'))
            if (-not $database) { throw '没有选择题库。' }
        }
        if ($database) {
            Write-Host "本机题库 $database" -ForegroundColor Cyan
            if ($choice -in '1','2') {
                Write-Host '内置题库会把题目、答案、分类和配图随安装包上传到 EAS，提交时也会交给 Apple。所有安装者都能读取。' -ForegroundColor Yellow
                $include = (Read-Host '随包上传这份题库并在首次启动时导入？输入 y 确认，回车不包含').Trim()
                if ($include -in '','n') { $database = $null }
                elseif ($include -ne 'y') { throw '输入无效，已停止。' }
            }
        }
        if (-not $database) {
            Write-Host '未内置个人题库。新安装仅含示例题，可用 sync-ios-bank.bat 在局域网同步，或选 5 导出文件。' -ForegroundColor Yellow
        }
        if (-not (Test-Path 'node_modules\.bin\cap.cmd') -or -not (Test-Path 'node_modules\.bin\vite.cmd') -or
            -not (Test-Path 'node_modules\.bin\tsx.cmd') -or -not (Test-Path 'node_modules\jsqr\package.json') -or
            -not (Test-Path 'node_modules\qrcode\package.json') -or -not (Test-Path 'node_modules\@types\qrcode\package.json')) {
            Write-Host '正在安装手机端依赖…'
            & npm.cmd ci --no-audit --no-fund
            if ($LASTEXITCODE -ne 0) { throw '安装依赖失败。' }
        }
        if ($choice -eq '6') {
            & npm.cmd run sync:bank -- --db $database
            if ($LASTEXITCODE -ne 0) { throw '题库同步服务未正常运行，请检查上方提示。' }
            return
        }
        if ($choice -eq '5') {
            Write-Host '导出文件含个人学习资料，请勿公开分享。新版 App 可将 AI 资料补到已有题目上。' -ForegroundColor Yellow
            $out = Join-Path $PSScriptRoot ('output\mobile\DeepTutor-Questions-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.json')
            & npm.cmd run snapshot:bank -- --db $database --out $out
            if ($LASTEXITCODE -ne 0) { throw '导出失败，请检查上方提示。' }
            return
        }
        Write-Host '正在构建离线页面并同步 iOS 插件…' -ForegroundColor Cyan
        & npm.cmd run ios:sync | Where-Object { $_ -notmatch 'dist/assets/' }
        if ($LASTEXITCODE -ne 0) { throw '本地构建或同步失败，未上传。' }
    }

    # Use a fresh project root even when launched inside a larger Git repository.
    $tempRoot = (Resolve-Path -LiteralPath ([IO.Path]::GetTempPath())).Path
    $stage = Join-Path $tempRoot ('deeptutor-ios-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $stage | Out-Null
    try {
        & node.exe 'scripts\stage-ios.mjs' $stage $choice $bundle
        if ($LASTEXITCODE -ne 0) { throw '准备 iOS 工程失败，未上传。' }
        if ($database) {
            & npm.cmd run snapshot:bank -- --db $database --stage $stage
            if ($LASTEXITCODE -ne 0) { throw '题库核验失败，已停止打包，未上传。' }
        }
        if ($choice -eq '4') {
            Write-Host '本地检查通过。没有登录、上传、签名或生成 IPA。' -ForegroundColor Green
            return
        }

        $previousNoVcs = $env:EAS_NO_VCS
        $previousRoot = $env:EAS_PROJECT_ROOT
        Push-Location -LiteralPath $stage
        try {
            $env:EAS_NO_VCS = '1'
            $env:EAS_PROJECT_ROOT = $stage
            & npx.cmd --yes "eas-cli@$easVersion" whoami
            if ($LASTEXITCODE -ne 0) { Invoke-DeepTutorEas @('login') }
            if (-not $linked) {
                Invoke-DeepTutorEas @('init')
                $expo = (Get-Content 'app.json' -Raw -Encoding UTF8 | ConvertFrom-Json).expo
                $projectId = $expo.extra.eas.projectId
                if (-not $projectId) { throw 'EAS 尚未关联项目，已停止打包。' }
                $link = [ordered]@{
                    projectId = $projectId
                    owner = $expo.owner
                    slug = $expo.slug
                    bundleIdentifier = (Get-Content 'ios\App\capacitor.config.json' -Raw -Encoding UTF8 | ConvertFrom-Json).appId
                }
                $link | ConvertTo-Json | Out-File -LiteralPath $linkFile -Encoding utf8 -NoClobber
                Write-Host "已保存项目关联到 $linkFile"
            }
            switch ($choice) {
                '1' {
                    $register = (Read-Host '先扫码登记 iPhone？回车确认，已登记输入 n').Trim()
                    if ($register -in '','y') { Invoke-DeepTutorEas @('device:create') }
                    elseif ($register -ne 'n') { throw '输入无效，已停止。' }
                    Invoke-DeepTutorEas @('build','--platform','ios','--profile','preview')
                    Write-Host '请打开上方 EAS 构建链接，在已登记的 iPhone 上安装。'
                }
                '2' {
                    Invoke-DeepTutorEas @('build','--platform','ios','--profile','production','--auto-submit')
                }
                '3' {
                    Invoke-DeepTutorEas @('submit','--platform','ios','--profile','production','--latest')
                }
            }
            if ($choice -in '2','3') {
                Write-Host '请在上方 EAS 链接确认提交状态。Apple 处理完成后，到 App Store Connect → TestFlight 分配测试人员。'
            }
        } finally {
            $env:EAS_NO_VCS = $previousNoVcs
            $env:EAS_PROJECT_ROOT = $previousRoot
            Pop-Location
        }
    } finally {
        $folder = Get-Item -LiteralPath $stage -Force -ErrorAction SilentlyContinue
        if ($folder -and $folder.FullName -eq $stage -and $folder.Parent.FullName -eq $tempRoot.TrimEnd('\') -and
            $folder.Name -match '^deeptutor-ios-[a-f0-9]{32}$' -and -not ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            Remove-Item -LiteralPath $folder.FullName -Recurse -Force
        }
    }
}

Push-Location -LiteralPath $mobile
try {
    Start-DeepTutorIosBuild
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
} finally { Pop-Location }
