"""
src/code_exec/ui/notify.py - System sounds and desktop notifications.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


def play_system_sound(sound_name: str | None = None, is_error: bool = False) -> bool:
    """
    Plays a crisp system sound directly via audio hardware (bypassing Notification Center).
    On macOS: uses afplay with /System/Library/Sounds (e.g. Hero, Ping, Sosumi).
    On Linux: uses paplay with /usr/share/sounds.
    """
    chosen = sound_name or ("Sosumi" if is_error else "Hero")
    try:
        if sys.platform == "darwin":
            for ext in (".aiff", ".caf"):
                path = Path(f"/System/Library/Sounds/{chosen}{ext}")
                if path.exists():
                    subprocess.Popen(
                        ["afplay", str(path)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return True
        elif sys.platform.startswith("linux"):
            if shutil.which("paplay"):
                for folder in ["/usr/share/sounds/freedesktop/stereo", "/usr/share/sounds"]:
                    p = Path(folder) / f"{chosen.lower()}.oga"
                    if p.exists():
                        subprocess.Popen(
                            ["paplay", str(p)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        return True
    except Exception:
        pass

    try:
        sys.stdout.write("\a")
        sys.stdout.flush()
        return True
    except Exception:
        pass
    return False


def send_notification(
    title: str,
    message: str,
    subtitle: str = "",
    sound: str | None = None,
    is_error: bool = False,
) -> bool:
    """
    Sends a native system notification and plays a distinct system sound.
    Never throws exceptions.
    """
    title = (title or "code-exec")[:80]
    subtitle = (subtitle or "")[:80]
    message = (message or "")[:200]
    chosen_sound = sound or ("Sosumi" if is_error else "Hero")

    # 1. Play sound directly via audio hardware so it is ALWAYS heard even if banners are silenced
    play_system_sound(chosen_sound, is_error=is_error)

    # 2. Display desktop notification banner
    try:
        if sys.platform == "darwin":
            clean_t = title.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
            clean_s = subtitle.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
            clean_m = message.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")

            script = f'display notification "{clean_m}" with title "{clean_t}"'
            if clean_s:
                script += f' subtitle "{clean_s}"'
            if chosen_sound:
                script += f' sound name "{chosen_sound}"'

            subprocess.run(
                ["osascript", "-e", script],
                timeout=3,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True

        elif sys.platform.startswith("linux"):
            if shutil.which("notify-send"):
                urgency = "critical" if is_error else "normal"
                head = f"{title}: {subtitle}" if subtitle else title
                subprocess.run(
                    ["notify-send", head, message, f"--urgency={urgency}", "-a", "code-exec"],
                    timeout=3,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True

        elif sys.platform == "win32":
            ps_script = f'''
$head = "{title}"
$body = "{message}"
try {{
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
    $template = @"
<toast>
    <visual>
        <binding template="ToastText02">
            <text id="1">$head</text>
            <text id="2">$body</text>
        </binding>
    </visual>
</toast>
"@
    $xml = New-Object Windows.Data.Xml.Dom.XmlDocument
    $xml.LoadXml($template)
    $toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
    [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("code-exec").Show($toast)
}} catch {{}}
'''
            subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
                timeout=3,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True

    except Exception:
        pass

    return False
