# app/ui/main_window_parts/about_handler.py
import logging
import subprocess


class AboutHandler:
    def __init__(self, log_panel, log=None):
        """`log(level, message, stage=...)` : journal structuré (optionnel)."""
        self.log_panel = log_panel
        self._log = log

    def _emit(self, level: str, message: str) -> None:
        if self._log is not None:
            self._log(level, message, stage="fallback")
        else:
            self.log_panel.append(f"[FALLBACK] {message}")

    def try_open_about_only(self, app_name: str) -> bool:
        if not app_name:
            return False
        script = f'''
        try
            tell application "System Events"
                if not (exists process "{app_name}") then
                    return "NOT_RUNNING"
                end if
            end tell
            tell application "{app_name}" to activate
            delay 0.15
            tell application "System Events"
                tell process "{app_name}"
                    click menu item 1 of menu 1 of menu bar item "{app_name}" of menu bar 1
                end tell
            end tell
            return "OK"
        on error errMsg
            return "ERR:" & errMsg
        end try
        '''
        try:
            proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, check=False)
            return (proc.stdout or "").strip() == "OK"
        except Exception as exc:
            logging.exception("Erreur try_open_about_only: %s", exc)
            return False

    def fallback_open_app(self, app_name: str, app_path: str) -> None:
        try:
            if app_path:
                subprocess.run(["open", app_path], check=False)
            else:
                subprocess.run(["open", "-a", app_name], check=False)
            self._emit("INFO", f"App ouverte: {app_name or app_path}")
        except Exception as exc:
            logging.exception("Erreur fallback open app: %s", exc)
            self._emit("ERROR", f"erreur ouverture app: {exc}")
