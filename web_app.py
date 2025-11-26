import asyncio
import json
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional
import urllib.parse
import aiohttp

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, BackgroundTasks
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, FileResponse, StreamingResponse
from pydantic import BaseModel

import youtube_downloader as yd

app = FastAPI()

# Mount static files
app.mount("/static", StaticFiles(directory="static"), name="static")

# Global state for cancellation
current_cancel_event = threading.Event()

class FetchRequest(BaseModel):
    url: str
    cookies: Optional[str] = None

class DownloadRequest(BaseModel):
    url: str
    format_id: Optional[str] = None
    audio_only: bool = False
    output_path: str = "downloads"
    cookies: Optional[str] = None

# Store active websockets for progress updates
class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket):
        self.active_connections.remove(websocket)

    async def broadcast(self, message: dict):
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except Exception:
                pass

        # Run synchronous yt-dlp code in a separate thread to avoid blocking the event loop
        info = await asyncio.to_thread(yd.fetch_info, req.url, req.cookies)
        
        # Process formats similar to the GUI
        formats = yd._sorted_formats(info)
        video_formats, audio_formats = [], []
        
        for f in formats:
            if not f.get("format_id"):
                continue
            vcodec = f.get("vcodec")
            acodec = f.get("acodec")
            ext = (f.get("ext") or "").lower()

            if vcodec != "none" and acodec != "none" and ext == "mp4":
                video_formats.append(f)
            elif vcodec == "none" and acodec != "none":
                audio_formats.append(f)

        return {
            "title": info.get("title"),
            "thumbnail": info.get("thumbnail"),
            "duration": info.get("duration"),
            "video_formats": video_formats,
            "audio_formats": audio_formats
        }
    except Exception as e:
        return {"error": str(e)}

@app.post("/api/download")
async def start_download(req: DownloadRequest, background_tasks: BackgroundTasks):
    """
    Starts a download in a background thread.
    """
    global current_cancel_event
    current_cancel_event.clear()
    
    # Get the main loop to schedule coroutines from the thread
    main_loop = asyncio.get_running_loop()
    
    def clean_text(text: str) -> str:
        import re
        ansi_escape = re.compile(r"\x1B\[[0-9;]*[mK]")
        return ansi_escape.sub("", text)

    def run_download():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        
        try:
            # Broadcast start
            asyncio.run_coroutine_threadsafe(
                manager.broadcast({"status": "downloading", "_percent_str": "0%", "filename": "Starting..."}),
                main_loop
            )
            
            print(f"Starting download for: {req.url}")
            
            # Define progress hook
            def progress_hook(d):
                # Clean ANSI codes from strings
                clean_d = {}
                for k, v in d.items():
                    if isinstance(v, str):
                        clean_d[k] = clean_text(v)
                    else:
                        clean_d[k] = v
                
                if d['status'] == 'downloading':
                    # Clean up filename: remove path and identify stream type
                    raw_filename = clean_d.get('filename', '')
                    fname = Path(raw_filename).name
                    
                    status_prefix = ""
                    if ".f" in fname: # likely a temp fragment
                        if fname.endswith(".mp4") or fname.endswith(".webm"):
                             status_prefix = "[Video] "
                        elif fname.endswith(".m4a") or fname.endswith(".opus"):
                             status_prefix = "[Audio] "
                    
                    asyncio.run_coroutine_threadsafe(
                        manager.broadcast({
                            "status": "downloading",
                            "_percent_str": clean_d.get('_percent_str', '0%'),
                            "_speed_str": clean_d.get('_speed_str', ''),
                            "_eta_str": clean_d.get('_eta_str', ''),
                            "filename": f"{status_prefix}{fname}"
                        }),
                        main_loop
                    )
                elif d['status'] == 'finished':
                    asyncio.run_coroutine_threadsafe(
                        manager.broadcast({"status": "finished", "filename": clean_d.get('filename', '')}),
                        main_loop
                    )

            # Run download
            output_path = Path("downloads")
            ffmpeg_path = yd.find_ffmpeg(None)
            
            final_path = yd.download_video(
                req.url,
                req.format_id,
                output_path,
                req.audio_only,
                ffmpeg_path,
                progress_callback=progress_hook,
                cancel_event=current_cancel_event
            )
            
            print("Download finished successfully.")
            
            # Generate download URL
            download_url = ""
            if final_path:
                fname = Path(final_path).name
                download_url = f"/api/file/{fname}"
            
            asyncio.run_coroutine_threadsafe(
                manager.broadcast({
                    "status": "finished_all", 
                    "message": "Download completed successfully!",
                    "download_url": download_url
                }),
                main_loop
            )

        except Exception as e:
            print(f"Download error: {e}")
            error_msg = str(e)
            if "cancelled" in error_msg.lower() or "cancel" in error_msg.lower():
                asyncio.run_coroutine_threadsafe(
                    manager.broadcast({"status": "cancelled"}),
                    main_loop
                )
            else:
                asyncio.run_coroutine_threadsafe(
                    manager.broadcast({"error": str(e)}),
                    main_loop
                )
        finally:
            loop.close()

    # Start thread
    t = threading.Thread(target=run_download)
    t.start()

    return {"status": "started"}

@app.post("/api/cancel")
async def cancel_download():
    """
    Cancels the current download.
    """
    global current_cancel_event
    current_cancel_event.set()
    return {"status": "cancellation_requested"}

@app.get("/api/stream_download")
async def stream_download(url: str):
    try:
        # 1. Get video info without downloading
        info = await asyncio.to_thread(yd.fetch_info, url, None)
        
        # 2. Find best single file format (mp4)
        formats = info.get("formats", [])
        best_url = None
        filesize = None
        
        # Simple selection: find best 'mp4' that has both vcodec and acodec
        # or fallback to 'best'
        target_format = None
        for f in reversed(formats): # yt-dlp usually sorts worst to best
            if f.get("vcodec") != "none" and f.get("acodec") != "none" and f.get("ext") == "mp4":
                target_format = f
                break
        
        if not target_format:
             # Fallback to whatever is best
             target_format = formats[-1] if formats else None

        if target_format:
            best_url = target_format.get("url")
            filesize = target_format.get("filesize") or target_format.get("filesize_approx")

        if not best_url:
            return {"error": "Could not find a suitable format for streaming"}

        # 3. Stream the content
        filename = f"{info.get('title', 'video')}.mp4"
        encoded_filename = urllib.parse.quote(filename)
        
        async def iterfile():
            async with aiohttp.ClientSession() as session:
                async with session.get(best_url) as resp:
                    async for chunk in resp.content.iter_chunked(1024 * 1024): # 1MB chunks
                        yield chunk

        headers = {
            "Content-Disposition": f"attachment; filename*=utf-8''{encoded_filename}"
        }
        if filesize:
            headers["Content-Length"] = str(filesize)

        return StreamingResponse(iterfile(), media_type="video/mp4", headers=headers)

    except Exception as e:
        return {"error": str(e)}

@app.websocket("/api/ws/progress")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)