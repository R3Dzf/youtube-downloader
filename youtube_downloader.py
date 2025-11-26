import argparse
import json
import os
import sys
import re
import shutil
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Dict, List, Optional, Tuple

import yt_dlp
from yt_dlp.utils import DownloadCancelled


CONFIG_PATH = Path.home() / ".yt_downloader_gui.json"


def human_size(num_bytes: Any) -> str:
    """Return a human readable size string."""
    try:
        size = float(num_bytes)
    except (TypeError, ValueError):
        return "n/a"
    units = ["B", "KB", "MB", "GB"]
    for unit in units:
        if size < 1024:
            return f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}TB"


def fetch_info(url: str, cookiefile: Optional[str] = None) -> Dict[str, Any]:
    opts: Dict[str, Any] = {"quiet": True, "skip_download": True}
    if cookiefile:
        opts["cookiefile"] = cookiefile
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)


def _sorted_formats(info: Dict[str, Any]) -> List[Dict[str, Any]]:
    formats = info.get("formats", [])
    return sorted(
        formats,
        key=lambda f: (
            f.get("height") or 0,
            f.get("tbr") or 0,
        ),
        reverse=True,
    )


def _format_line(f: Dict[str, Any]) -> str:
    vcodec = f.get("vcodec")
    acodec = f.get("acodec")
    kind = "audio" if (vcodec == "none" and acodec != "none") else "video"
    res = f"{f.get('height') or '-'}p"
    fps = f.get("fps") or "-"
    ext = f.get("ext") or "-"
    size = human_size(f.get("filesize") or f.get("filesize_approx"))
    return (
        f"{str(f.get('format_id')).rjust(5)} | {kind:5} | {res:10} | {str(fps):>3} | {ext:3} | "
        f"{(vcodec or '-'):10} / {(acodec or '-'):8} | {size}"
    )


def list_formats(info: Dict[str, Any]) -> List[str]:
    # Sort by resolution then bitrate so the list is easy to scan.
    sorted_formats = _sorted_formats(info)

    print("Available formats (itag  | type | resolution | fps | ext | vcodec / acodec | size):")
    for f in sorted_formats:
        print(_format_line(f))

    return [str(f.get("format_id")) for f in sorted_formats if f.get("format_id")]


def find_ffmpeg(user_supplied: Optional[str]) -> Optional[str]:
    """Find ffmpeg in user path, system PATH, or tools/ folder."""
    if user_supplied:
        path = Path(user_supplied).expanduser()
        if path.exists():
            return str(path)
        print(f"ffmpeg not found at provided path: {path}")

    from_path = shutil.which("ffmpeg")
    if from_path:
        return from_path

    tools_dir = Path(__file__).parent / "tools"
    if tools_dir.exists():
        found = next(tools_dir.rglob("ffmpeg.exe"), None) or next(tools_dir.rglob("ffmpeg"), None)
        if found:
            return str(found)

    return None


def load_config() -> Dict[str, Any]:
    if CONFIG_PATH.exists():
        try:
            with CONFIG_PATH.open("r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return {}
    return {}


def save_config(cfg: Dict[str, Any]) -> None:
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with CONFIG_PATH.open("w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=2)
    except Exception:
        pass


def download_video(
    url: str,
    fmt: Optional[str],
    output: Path,
    audio_only: bool,
    ffmpeg_path: Optional[str],
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    cookiefile: Optional[str] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Optional[str]:
    """
    Downloads a video using yt-dlp.
    """
    output.mkdir(parents=True, exist_ok=True)

    class MyLogger:
        def debug(self, msg):
            print(f"[yt-dlp] {msg}")
        def warning(self, msg):
            print(f"[yt-dlp WARNING] {msg}")
        def error(self, msg):
            print(f"[yt-dlp ERROR] {msg}")

    # Determine format selector
    if audio_only:
        format_selector = "bestaudio/best"
    elif fmt:
        # If a specific format is requested, try to merge it with best audio
        # This ensures we get audio even if the user selected a video-only stream (e.g. 1080p)
        # The /best fallback ensures we get something if the specific combo fails
        format_selector = f"{fmt}+bestaudio/best"
    else:
        format_selector = "bestvideo+bestaudio/best"

    ydl_opts = {
        "format": format_selector,
        "outtmpl": str(output / "%(title)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "nocheckcertificate": True,
        "logger": MyLogger(),
        "noprogress": False, # Keep progress output for progress_callback
        # Try to speed up segmented downloads (not all sites support this).
        "concurrent_fragment_downloads": 4,
        "retries": 10,
        "fragment_retries": 10,
        "continuedl": True,
        "merge_output_format": "mp4",
    }

    if progress_callback:
        ydl_opts["progress_hooks"] = [progress_callback]
    if cookiefile:
        ydl_opts["cookiefile"] = cookiefile

    if ffmpeg_path:
        ydl_opts["ffmpeg_location"] = ffmpeg_path
        print(f"Using ffmpeg at: {ffmpeg_path}")
    else:
        print("Warning: ffmpeg not found; muxing of separate video/audio formats may fail.")

    # print(f"Downloading with format: {format_selector}")
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        filename = ydl.prepare_filename(info)
        
        # If we forced a merge format, the final file will have that extension
        # but prepare_filename might return the original extension (e.g. .webm)
        if ydl_opts.get("merge_output_format"):
            base = str(Path(filename).with_suffix(''))
            merge_ext = ydl_opts["merge_output_format"]
            # Check if the merged file exists
            merged_filename = f"{base}.{merge_ext}"
            if Path(merged_filename).exists():
                return merged_filename
        
        return filename


class DownloaderGUI:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("YouTube Downloader")
        self.root.geometry("720x480")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.config = load_config()

        self.url_var = tk.StringVar()
        self.output_var = tk.StringVar(value=self.config.get("output", str(Path("downloads").absolute())))
        self.ffmpeg_var = tk.StringVar(value=self.config.get("ffmpeg", find_ffmpeg(None) or ""))
        self.cookies_var = tk.StringVar(value=self.config.get("cookies", ""))
        self.audio_only_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="Paste a URL, then click 'Fetch formats'.")
        self.progress_var = tk.DoubleVar(value=0)
        self.current_duration: Optional[float] = None

        self.video_formats: List[Dict[str, Any]] = []
        self.audio_formats: List[Dict[str, Any]] = []
        self.last_download_path: Optional[Path] = None
        self.cancel_event = threading.Event()
        self.working = False

        self._build_ui()

        if "geometry" in self.config:
            try:
                self.root.geometry(self.config["geometry"])
            except Exception:
                pass

    def _build_ui(self) -> None:
        pad = {"padx": 6, "pady": 6}

        url_frame = ttk.Frame(self.root)
        url_frame.pack(fill="x", **pad)
        ttk.Label(url_frame, text="YouTube URL:").pack(side="left")
        ttk.Entry(url_frame, textvariable=self.url_var).pack(side="left", fill="x", expand=True, padx=4)
        ttk.Button(url_frame, text="Paste", command=self.paste_url).pack(side="left", padx=(0, 4))
        self.fetch_btn = ttk.Button(url_frame, text="Fetch formats", command=self.fetch_formats)
        self.fetch_btn.pack(side="left")

        list_frame = ttk.Frame(self.root)
        list_frame.pack(fill="both", expand=True, **pad)
        ttk.Label(list_frame, text="Video formats (MP4 with audio only):").pack(anchor="w")
        self.video_tree = self._build_tree(list_frame)
        ttk.Label(list_frame, text="Audio formats:").pack(anchor="w", pady=(6, 0))
        self.audio_tree = self._build_tree(list_frame)

        options_frame = ttk.Frame(self.root)
        options_frame.pack(fill="x", **pad)
        ttk.Checkbutton(options_frame, text="Audio only", variable=self.audio_only_var).pack(side="left")

        output_frame = ttk.Frame(self.root)
        output_frame.pack(fill="x", **pad)
        ttk.Label(output_frame, text="Output folder:").pack(side="left")
        ttk.Entry(output_frame, textvariable=self.output_var).pack(side="left", fill="x", expand=True, padx=4)
        ttk.Button(output_frame, text="Browse", command=self.browse_output).pack(side="left")

        ffmpeg_frame = ttk.Frame(self.root)
        ffmpeg_frame.pack(fill="x", **pad)
        ttk.Label(ffmpeg_frame, text="ffmpeg path (auto if empty):").pack(side="left")
        ttk.Entry(ffmpeg_frame, textvariable=self.ffmpeg_var).pack(side="left", fill="x", expand=True, padx=4)
        ttk.Button(ffmpeg_frame, text="Browse", command=self.browse_ffmpeg).pack(side="left")

        cookies_frame = ttk.Frame(self.root)
        cookies_frame.pack(fill="x", **pad)
        ttk.Label(cookies_frame, text="cookies.txt (optional):").pack(side="left")
        ttk.Entry(cookies_frame, textvariable=self.cookies_var).pack(side="left", fill="x", expand=True, padx=4)
        ttk.Button(cookies_frame, text="Browse", command=self.browse_cookies).pack(side="left")

        actions = ttk.Frame(self.root)
        actions.pack(fill="x", **pad)
        self.download_btn = ttk.Button(actions, text="Download", command=self.download_selected)
        self.download_btn.pack(side="left")
        self.cancel_btn = ttk.Button(actions, text="Cancel", command=self.cancel, state="disabled")
        self.cancel_btn.pack(side="left", padx=(6, 0))
        self.open_btn = ttk.Button(actions, text="Open folder", command=self.open_folder, state="disabled")
        self.open_btn.pack(side="left", padx=(6, 0))
        self.progress = ttk.Progressbar(actions, length=160, variable=self.progress_var, mode="determinate")
        self.progress.pack(side="left", padx=8)
        ttk.Label(actions, textvariable=self.status_var).pack(side="left", padx=8)

    def browse_output(self) -> None:
        folder = filedialog.askdirectory(initialdir=self.output_var.get() or ".")
        if folder:
            self.output_var.set(folder)
            self.config["output"] = folder
            save_config(self.config)

    def browse_ffmpeg(self) -> None:
        file_path = filedialog.askopenfilename(title="Select ffmpeg executable")
        if file_path:
            self.ffmpeg_var.set(file_path)
            self.config["ffmpeg"] = file_path
            save_config(self.config)

    def browse_cookies(self) -> None:
        file_path = filedialog.askopenfilename(title="Select cookies.txt")
        if file_path:
            self.cookies_var.set(file_path)
            self.config["cookies"] = file_path
            save_config(self.config)

    def paste_url(self) -> None:
        try:
            text = self.root.clipboard_get()
        except tk.TclError:
            text = ""
        if text:
            self.url_var.set(text.strip())
        else:
            messagebox.showinfo("Clipboard", "Clipboard is empty.")

    def fetch_formats(self) -> None:
        url = self.url_var.get().strip()
        if not url:
            messagebox.showwarning("Missing URL", "Please paste a YouTube URL.")
            return
        self.cancel_event.clear()
        self.set_working(True, "Fetching formats...")

        def task() -> None:
            try:
                info = fetch_info(url, self.cookies_var.get() or None)
                if self.cancel_event.is_set():
                    self.set_status("Cancelled.")
                    self.set_working(False)
                    return
                self.current_duration = info.get("duration")
                self.video_formats, self.audio_formats = self._split_formats(_sorted_formats(info))
                self.root.after(0, self.update_lists)
                self.set_status("Formats loaded. Select one or click Download for best.")
            except Exception as exc:
                self.set_status(f"Failed to fetch: {exc}")
                messagebox.showerror("Error", f"Could not fetch info:\n{exc}")
            finally:
                self.set_working(False)

        threading.Thread(target=task, daemon=True).start()

    def update_lists(self) -> None:
        self._fill_tree(self.video_tree, self.video_formats, self.current_duration)
        self._fill_tree(self.audio_tree, self.audio_formats, self.current_duration)

    def download_selected(self) -> None:
        url = self.url_var.get().strip()
        if not url:
            messagebox.showwarning("Missing URL", "Please paste a YouTube URL.")
            return
        self.cancel_event.clear()
        self.set_working(True, "Starting download...")
        self.open_btn.state(["disabled"])

        chosen_fmt = None
        if not self.audio_only_var.get():
            selection = self.video_tree.selection()
            if selection:
                idx = int(selection[0])
                chosen_fmt = str(self.video_formats[idx].get("format_id"))
        else:
            selection = self.audio_tree.selection()
            if selection:
                idx = int(selection[0])
                chosen_fmt = str(self.audio_formats[idx].get("format_id"))

        output_dir = Path(self.output_var.get()).expanduser()
        ffmpeg_path = find_ffmpeg(self.ffmpeg_var.get() or None)
        final_path: List[Optional[str]] = [None]

        def progress_hook(d: Dict[str, Any]) -> None:
            if self.cancel_event.is_set():
                raise DownloadCancelled("User cancelled")
            if d.get("status") == "downloading":
                pct = self._clean_text(d.get("_percent_str") or "")
                speed = self._clean_text(d.get("_speed_str") or "")
                eta = self._clean_text(d.get("_eta_str") or "")
                text = f"Downloading... {pct} at {speed}, ETA {eta}".strip()
                try:
                    pct_value = float(pct.replace("%", "").strip())
                except ValueError:
                    pct_value = 0.0
                self.root.after(0, lambda: self.progress_var.set(pct_value))
                path_str = d.get("filename") or d.get("info_dict", {}).get("_filename")
                if path_str:
                    final_path[0] = path_str
            elif d.get("status") == "finished":
                text = "Download finished. Processing..."
                self.root.after(0, lambda: self.progress_var.set(100.0))
                path_str = d.get("info_dict", {}).get("_filename") or d.get("filename")
                if path_str:
                    final_path[0] = path_str
            else:
                text = d.get("status", "Working...")
            self.set_status(text)

        def task() -> None:
            self.root.after(0, lambda: self.progress_var.set(0))
            try:
                download_video(
                    url=url,
                    fmt=chosen_fmt,
                    output=output_dir,
                    audio_only=self.audio_only_var.get(),
                    ffmpeg_path=ffmpeg_path,
                    progress_callback=progress_hook,
                    cookiefile=self.cookies_var.get() or None,
                )
                saved_path = Path(final_path[0]).resolve() if final_path[0] else output_dir
                self.last_download_path = saved_path if saved_path.exists() else None
                size_text = ""
                if saved_path.exists():
                    size_text = f" ({human_size(saved_path.stat().st_size)})"
                self.set_status(f"Done. Saved to {saved_path}{size_text}")
                self.root.after(0, lambda: self.open_btn.state(["!disabled"]))
                self.config["output"] = str(output_dir)
                save_config(self.config)
            except DownloadCancelled:
                self.set_status("Cancelled by user.")
                self.root.after(0, lambda: self.progress_var.set(0))
            except Exception as exc:
                self.set_status(f"Error: {exc}")
                messagebox.showerror("Download failed", str(exc))
            finally:
                self.set_working(False)

        threading.Thread(target=task, daemon=True).start()

    def set_status(self, text: str) -> None:
        clean = self._clean_text(text)
        self.root.after(0, lambda: self.status_var.set(clean))

    def set_working(self, working: bool, status: Optional[str] = None) -> None:
        self.working = working
        state = "disabled" if working else "normal"
        for btn in (self.fetch_btn, self.download_btn):
            btn.state([state] if state == "disabled" else ["!disabled"])
        self.cancel_btn.state(["!disabled" if working else "disabled"])
        if working:
            self.open_btn.state(["disabled"])
        if status:
            self.set_status(status)

    def cancel(self) -> None:
        if not self.working:
            return
        self.cancel_event.set()
        self.set_status("Cancelling...")

    def open_folder(self) -> None:
        target: Path
        if self.last_download_path and self.last_download_path.exists():
            target = self.last_download_path if self.last_download_path.is_dir() else self.last_download_path.parent
        else:
            target = Path(self.output_var.get()).expanduser()
        if not target.exists():
            messagebox.showinfo("Open folder", f"Folder not found: {target}")
            return
        try:
            if os.name == "nt":
                os.startfile(str(target))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                os.system(f'open "{target}"')
            else:
                os.system(f'xdg-open "{target}"')
        except Exception as exc:
            messagebox.showerror("Open folder failed", str(exc))

    def on_close(self) -> None:
        try:
            self.config["output"] = self.output_var.get()
            self.config["ffmpeg"] = self.ffmpeg_var.get()
            self.config["cookies"] = self.cookies_var.get()
            self.config["geometry"] = self.root.winfo_geometry()
            save_config(self.config)
        finally:
            self.root.destroy()

    @staticmethod
    def _clean_text(text: str) -> str:
        # Remove control characters/ANSI sequences to avoid mojibake.
        ansi_escape = re.compile(r"\x1B\[[0-9;]*[mK]")
        text = ansi_escape.sub("", text)
        return "".join(ch for ch in text if ch.isprintable() or ch.isspace())

    def _split_formats(self, formats: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Return (video_with_audio_mp4, audio_only) lists."""
        videos, audios = [], []
        for f in formats:
            if not f.get("format_id"):
                continue
            vcodec = f.get("vcodec")
            acodec = f.get("acodec")
            ext = (f.get("ext") or "").lower()

            if vcodec != "none" and acodec != "none" and ext == "mp4":
                videos.append(f)
            elif vcodec == "none" and acodec != "none":
                audios.append(f)
        return videos, audios

    def _build_tree(self, parent: tk.Widget) -> ttk.Treeview:
        columns = ("itag", "res", "fps", "ext", "vcodec", "acodec", "size")
        tree = ttk.Treeview(parent, columns=columns, show="headings", height=6)
        headings = {
            "itag": "itag",
            "res": "Res",
            "fps": "FPS",
            "ext": "Ext",
            "vcodec": "Video",
            "acodec": "Audio",
            "size": "Size",
        }
        for col, text in headings.items():
            tree.heading(col, text=text)
            tree.column(col, width=80 if col not in ("vcodec", "acodec") else 120, anchor="center")
        tree.pack(fill="both", expand=True, pady=(2, 4))
        return tree

    def _fill_tree(self, tree: ttk.Treeview, items: List[Dict[str, Any]], duration: Optional[float]) -> None:
        tree.delete(*tree.get_children())
        for idx, f in enumerate(items):
            res = f"{f.get('height') or '-'}p"
            fps = f.get("fps") or "-"
            ext = f.get("ext") or "-"
            size = self._size_text(f, duration)
            tree.insert(
                "",
                "end",
                iid=str(idx),
                values=(
                    f.get("format_id"),
                    res,
                    fps,
                    ext,
                    f.get("vcodec") or "-",
                    f.get("acodec") or "-",
                    size,
                ),
            )

    @staticmethod
    def _size_text(fmt: Dict[str, Any], duration: Optional[float]) -> str:
        if fmt.get("filesize"):
            return human_size(fmt["filesize"])
        if fmt.get("filesize_approx"):
            return human_size(fmt["filesize_approx"])
        tbr = fmt.get("tbr")
        if duration and tbr:
            approx_bytes = duration * float(tbr) * 125  # tbr kbps -> bytes/sec
            return f"~{human_size(approx_bytes)}"
        return "n/a"

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download a YouTube video with the quality you want.",
    )
    parser.add_argument(
        "url",
        nargs="?",
        help="YouTube video URL (optional when using --gui).",
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        help="Launch a simple graphical interface.",
    )
    parser.add_argument(
        "--itag",
        help="Download a specific itag (use --itag after running with --list or interactively).",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List available formats and exit.",
    )
    parser.add_argument(
        "--audio-only",
        action="store_true",
        help="Download best available audio only (m4a if possible).",
    )
    parser.add_argument(
        "--output",
        default="downloads",
        help="Output directory (default: downloads)",
    )
    parser.add_argument(
        "--ffmpeg",
        help="Path to ffmpeg binary (auto-detected from PATH or tools/ if omitted).",
    )
    parser.add_argument(
        "--cookies",
        help="Path to cookies.txt (optional, for age/login restricted videos).",
    )

    args = parser.parse_args()

    if args.gui:
        DownloaderGUI().run()
        return

    if not args.url:
        parser.error("the following arguments are required: url")

    output_dir = Path(args.output)
    ffmpeg_path = find_ffmpeg(args.ffmpeg)
    cookies = args.cookies

    info = fetch_info(args.url, cookies)
    available_itags = list_formats(info)

    if args.list:
        return

    chosen_itag = args.itag
    if not chosen_itag and not args.audio_only:
        user_choice = input("Enter itag to download or press Enter for best quality: ").strip()
        if user_choice:
            if user_choice not in available_itags:
                print("Invalid itag selected; downloading best quality instead.")
            else:
                chosen_itag = user_choice

    try:
        download_video(
            args.url,
            chosen_itag,
            output_dir,
            args.audio_only,
            ffmpeg_path,
            cookiefile=cookies,
        )
    except Exception as exc:  # pragma: no cover - simple CLI error path
        print(f"Download failed: {exc}")


if __name__ == "__main__":
    main()
