param(
    [Parameter(Mandatory = $true)]
    [string]$AppDir,
    [string]$ExeName = "EvoInterpreter.exe",
    [string]$AppName = "EvoInterpreter",
    [string]$AppUserModelId = "EvoInterpreter.Desktop.App",
    [switch]$CreateStartMenu,
    [switch]$IsCommonScope,
    [string[]]$ScanRoots
)

# 3.x names: pins and desktop icons made by the old version are turned into the new app
$OldExeName = "TeamsLiveTranslator.exe"
$OldNames = @("Teams Live Translator", "TeamsLiveTranslator")

$ErrorActionPreference = "Stop"

$AppDir = $AppDir.TrimEnd('\', '/')
$exePath = Join-Path $AppDir $ExeName
if (-not (Test-Path -LiteralPath $exePath)) {
    Write-Output "SKIP_MISSING_EXE=$exePath"
    exit 0
}

$csharp = @'
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

public static class TltShortcutHelper {
    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    public struct PROPERTYKEY {
        public Guid fmtid;
        public uint pid;
    }

    [StructLayout(LayoutKind.Explicit)]
    public struct PROPVARIANT : IDisposable {
        [FieldOffset(0)] public ushort vt;
        [FieldOffset(8)] public IntPtr pwszVal;

        public static PROPVARIANT FromString(string val) {
            return new PROPVARIANT { vt = 31, pwszVal = Marshal.StringToCoTaskMemUni(val) };
        }
        public string AsString() {
            if (vt == 31 && pwszVal != IntPtr.Zero) return Marshal.PtrToStringUni(pwszVal);
            if (vt == 30 && pwszVal != IntPtr.Zero) return Marshal.PtrToStringAnsi(pwszVal);
            return "";
        }
        public void Dispose() {
            PropVariantClear(ref this);
        }
    }

    [DllImport("ole32.dll")]
    private static extern int PropVariantClear(ref PROPVARIANT pvar);

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    private static extern void SHChangeNotify(int wEventId, uint uFlags, IntPtr dwItem1, IntPtr dwItem2);

    [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
    private class ShellLink {}

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
    private interface IShellLinkW {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszFile, int cch, IntPtr pfd, uint fFlags);
        void GetIDList(out IntPtr ppidl);
        void SetIDList(IntPtr pidl);
        void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszName, int cch);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string pszName);
        void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszDir, int cch);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string pszDir);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszArgs, int cch);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string pszArgs);
        void GetHotkey(out ushort pwHotkey);
        void SetHotkey(ushort wHotkey);
        void GetShowCmd(out int piShowCmd);
        void SetShowCmd(int iShowCmd);
        void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszIconPath, int cch, out int piIcon);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string pszIconPath, int iIcon);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string pszPathRel, uint dwReserved);
        void Resolve(IntPtr hwnd, uint fFlags);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string pszFile);
    }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")]
    private interface IPropertyStore {
        int GetCount(out uint cProps);
        int GetAt(uint iProp, out PROPERTYKEY pkey);
        int GetValue(ref PROPERTYKEY key, out PROPVARIANT pv);
        int SetValue(ref PROPERTYKEY key, ref PROPVARIANT pv);
        int Commit();
    }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("0000010b-0000-0000-C000-000000000046")]
    private interface IPersistFile {
        int GetClassID(out Guid pClassID);
        int IsDirty();
        int Load([MarshalAs(UnmanagedType.LPWStr)] string pszFileName, uint dwMode);
        int Save([MarshalAs(UnmanagedType.LPWStr)] string pszFileName, bool fRemember);
        int SaveCompleted([MarshalAs(UnmanagedType.LPWStr)] string pszFileName);
        int GetCurFile([MarshalAs(UnmanagedType.LPWStr)] out string ppszFileName);
    }

    private static PROPERTYKEY PKEY_AppUserModel_ID = new PROPERTYKEY {
        fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"),
        pid = 5
    };

    public static string GetTarget(string lnkPath) {
        try {
            var link = (IShellLinkW)new ShellLink();
            var persist = (IPersistFile)link;
            Marshal.ThrowExceptionForHR(persist.Load(lnkPath, 0));
            var sb = new StringBuilder(1024);
            link.GetPath(sb, sb.Capacity, IntPtr.Zero, 0);
            return sb.ToString();
        } catch {
            return "";
        }
    }

    public static void UpsertShortcut(string lnkPath, string targetPath, string workDir, string iconPath, string aumid, string desc) {
        var dir = Path.GetDirectoryName(lnkPath);
        if (!string.IsNullOrEmpty(dir) && !Directory.Exists(dir)) {
            Directory.CreateDirectory(dir);
        }
        var link = (IShellLinkW)new ShellLink();
        var persist = (IPersistFile)link;
        if (File.Exists(lnkPath)) {
            try { persist.Load(lnkPath, 2); } catch { }
        }
        link.SetPath(targetPath);
        if (!string.IsNullOrEmpty(workDir)) link.SetWorkingDirectory(workDir);
        if (!string.IsNullOrEmpty(iconPath)) link.SetIconLocation(iconPath, 0);
        if (!string.IsNullOrEmpty(desc)) link.SetDescription(desc);

        if (!string.IsNullOrEmpty(aumid)) {
            var store = (IPropertyStore)link;
            using (var pv = PROPVARIANT.FromString(aumid)) {
                var p = pv;
                Marshal.ThrowExceptionForHR(store.SetValue(ref PKEY_AppUserModel_ID, ref p));
            }
            Marshal.ThrowExceptionForHR(store.Commit());
        }
        Marshal.ThrowExceptionForHR(persist.Save(lnkPath, true));
    }

    public static void NotifyShell() {
        SHChangeNotify(0x08000000, 0x0000, IntPtr.Zero, IntPtr.Zero);
    }
}
'@

if (-not ("TltShortcutHelper" -as [type])) {
    Add-Type -TypeDefinition $csharp -Language CSharp
}

$updated = 0

if ($CreateStartMenu) {
    $programsDir = if ($IsCommonScope) {
        [Environment]::GetFolderPath("CommonPrograms")
    } else {
        [Environment]::GetFolderPath("Programs")
    }
    if ($programsDir) {
        try {
            $groupDir = Join-Path $programsDir $AppName
            $appLnk = Join-Path $groupDir "$AppName.lnk"
            [TltShortcutHelper]::UpsertShortcut($appLnk, $exePath, $AppDir, $exePath, $AppUserModelId, $AppName)
            $updated++

            $uninsExe = Join-Path $AppDir "unins000.exe"
            if (Test-Path -LiteralPath $uninsExe) {
                $uninsLnk = Join-Path $groupDir "Uninstall $AppName.lnk"
                [TltShortcutHelper]::UpsertShortcut($uninsLnk, $uninsExe, $AppDir, $uninsExe, "", "Uninstall $AppName")
                $updated++
            }
        } catch {
            Write-Output "SKIP_STARTMENU=$($_.Exception.Message)"
        }
    }
}

if (-not $ScanRoots -or $ScanRoots.Count -eq 0) {
    $userPinned = Join-Path $env:APPDATA "Microsoft\Internet Explorer\Quick Launch\User Pinned"
    $ScanRoots = @(
        (Join-Path $userPinned "TaskBar"),
        (Join-Path $userPinned "StartMenu"),
        (Join-Path $userPinned "ImplicitAppShortcuts"),
        ([Environment]::GetFolderPath("DesktopDirectory")),
        (Join-Path ([Environment]::GetFolderPath("Programs")) $AppName)
    )
    if ($IsCommonScope) {
        $ScanRoots += @(
            ([Environment]::GetFolderPath("CommonDesktopDirectory")),
            (Join-Path ([Environment]::GetFolderPath("CommonPrograms")) $AppName)
        )
    }
}

foreach ($root in $ScanRoots) {
    if (-not $root -or -not (Test-Path -LiteralPath $root)) { continue }
    $links = Get-ChildItem -LiteralPath $root -Filter "*.lnk" -Recurse -ErrorAction SilentlyContinue
    foreach ($lnk in $links) {
        $base = [System.IO.Path]::GetFileNameWithoutExtension($lnk.Name)
        if ($base -like "Uninstall*") { continue }
        $target = [TltShortcutHelper]::GetTarget($lnk.FullName)
        $leaf = if ($target) { [System.IO.Path]::GetFileName($target) } else { "" }
        $matchesExe = $leaf -and (($leaf -ieq $ExeName) -or ($leaf -ieq $OldExeName))
        $oldName = @($OldNames | Where-Object { $base -like "*$_*" }).Count -gt 0
        $matchesName = ($base -like "*$AppName*") -or $oldName
        if ($matchesExe -or $matchesName) {
            try {
                $path = $lnk.FullName
                # Desktop icon: the visible name changes too, and the 3.x uninstaller would delete the old name.
                # Taskbar pins keep their file name (Windows finds them by it).
                if ($oldName -and $path -notlike "*\User Pinned\*") {
                    $renamed = Join-Path $lnk.DirectoryName "$AppName.lnk"
                    if (Test-Path -LiteralPath $renamed) { Remove-Item -LiteralPath $path -Force } else { Move-Item -LiteralPath $path -Destination $renamed }
                    $path = $renamed
                }
                [TltShortcutHelper]::UpsertShortcut($path, $exePath, $AppDir, $exePath, $AppUserModelId, $AppName)
                $updated++
            } catch {
                Write-Output "SKIP_LNK=$($lnk.FullName): $($_.Exception.Message)"
            }
        }
    }
}

[TltShortcutHelper]::NotifyShell()
Write-Output "SHORTCUTS_REPAIRED=$updated"
