"""meme3d Studio local web app (FastAPI + browser UI)."""
from __future__ import annotations

import io
import json
import os
import sys
import uuid
import zipfile
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response

import studio_core as S

if getattr(sys, 'frozen', False):
    # PyInstaller one-file build: static/ sits beside the bundled code in _MEIPASS.
    BASE = Path(getattr(sys, '_MEIPASS', Path(sys.executable).resolve().parent))
else:
    BASE = Path(__file__).resolve().parent
STATIC = BASE / 'static'
PRESET_FILE = BASE / 'presets_user.json'
STORE: dict[str, object] = {}

app = FastAPI(title='meme3d Studio')


def _read_presets():
    if not PRESET_FILE.exists():
        return {}
    try:
        data = json.loads(PRESET_FILE.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_presets(data):
    PRESET_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')


def _preset_list(data):
    return [{'name': k, 'preset': v} for k, v in data.items()]


@app.get('/')
def index():
    return FileResponse(str(STATIC / 'index.html'))


@app.get('/api/health')
def health():
    return {'ok': True}


@app.get('/api/presets')
def presets():
    return S.get_presets()


@app.get('/api/userpresets')
def userpresets():
    return {'presets': _preset_list(_read_presets())}


@app.post('/api/userpresets')
async def save_userpreset(payload: dict):
    name = (payload.get('name') or '').strip()
    preset = payload.get('preset')
    if not name:
        raise HTTPException(400, '请填写预设名称')
    if len(name) > 60:
        raise HTTPException(400, '预设名称过长（最多 60 字）')
    if not isinstance(preset, dict):
        raise HTTPException(400, '预设数据无效')
    data = _read_presets()
    data[name] = preset
    if len(data) > 200:
        raise HTTPException(400, '预设数量过多')
    _write_presets(data)
    return {'presets': _preset_list(data)}


@app.post('/api/userpresets/delete')
async def delete_userpreset(payload: dict):
    name = (payload.get('name') or '').strip()
    data = _read_presets()
    data.pop(name, None)
    _write_presets(data)
    return {'presets': _preset_list(data)}


@app.post('/api/overlay')
async def overlay(payload: dict):
    try:
        cfg = dict(payload['config'])
        W = int(payload['width'])
        H = int(payload['height'])
        labels = S.b64_decode(payload['labels_b64'], (H, W))
        return await run_in_threadpool(S.compute_overlay, labels, cfg)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, '预览布局失败: %r' % (e,))


@app.post('/api/process')
async def process(config: str = Form('{}'), image_id: str = Form(None),
                  file: UploadFile = File(None)):
    cfg = json.loads(config or '{}')
    if file is not None:
        data = await file.read()
        try:
            im = S.load_image(io.BytesIO(data))
        except Exception as e:
            raise HTTPException(400, '无法读取图片: %r' % (e,))
        image_id = str(uuid.uuid4())
        STORE[image_id] = im
    elif image_id and image_id in STORE:
        im = STORE[image_id]
    else:
        raise HTTPException(400, '没有图片，请先上传')
    try:
        res = await run_in_threadpool(S.process_image, im, cfg)
    except Exception as e:
        raise HTTPException(400, '处理失败: %r' % (e,))
    res['image_id'] = image_id
    return res


@app.post('/api/export')
async def export(payload: dict):
    try:
        cfg = dict(payload['config'])
        palette = list(payload['palette'])
        W = int(payload['width'])
        H = int(payload['height'])
        labels = S.b64_decode(payload['labels_b64'], (H, W))
        name = payload.get('name') or 'meme'
        name = ''.join(c for c in name if c.isalnum() or c in '-_')[:40] or 'meme'
        files, warnings = await run_in_threadpool(
            S.export_item, labels, cfg, palette, name=name,
            filament_types=payload.get('filament_types'),
            disabled_indices=payload.get('disabled_indices'),
            transparent_base=bool(payload.get('transparent_base')))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, '导出失败: %r' % (e,))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for fn, data in files.items():
            z.writestr(fn, data)
    return Response(content=buf.getvalue(), media_type='application/zip',
                    headers={'Content-Disposition': 'attachment; filename="meme3d_%s.zip"' % name})


@app.post('/api/batch')
async def batch(config: str = Form('{}'), palette_types: str = Form('[]'),
                disabled_indices: str = Form('[]'), transparent_base: str = Form('false'),
                files: list[UploadFile] = File(...)):
    """M4 batch mode: process many images with the same parameter set into one outer ZIP."""
    try:
        cfg = json.loads(config or '{}')
        ftypes = json.loads(palette_types or '[]')
        didx = json.loads(disabled_indices or '[]')
    except Exception as e:
        raise HTTPException(400, '批量参数无效: %r' % (e,))
    transparent = str(transparent_base).lower() in ('1', 'true', 'yes', 'on')
    if not files:
        raise HTTPException(400, '请选择至少一张图片')
    if len(files) > 40:
        raise HTTPException(400, '一次最多 40 张图片')
    buf = io.BytesIO()
    summary = []
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for n, uf in enumerate(files, 1):
            raw = uf.filename or ('image%d' % n)
            stem = Path(raw).stem
            safe = ''.join(c for c in stem if c.isalnum() or c in '-_')[:40] or ('image%d' % n)
            folder = '%03d_%s' % (n, safe)
            try:
                data = await uf.read()
                im = S.load_image(io.BytesIO(data))
                res = await run_in_threadpool(S.process_image, im, cfg)
                cfg2 = dict(cfg)
                cfg2['cell_mm'] = res['grid']['cell_mm']
                lab = S.b64_decode(res['labels_b64'], (res['grid']['H'], res['grid']['W']))
                out, warns = await run_in_threadpool(
                    S.export_item, lab, cfg2, list(res['palette']), name=safe,
                    filament_types=ftypes, disabled_indices=didx,
                    transparent_base=transparent)
                for fn, blob in out.items():
                    z.writestr(folder + '/' + fn, blob)
                summary.append('%03d\t%s\tOK\twarnings=%d' % (n, raw, len(warns)))
            except Exception as e:
                summary.append('%03d\t%s\tFAILED\t%r' % (n, raw, e))
        z.writestr('batch_summary.txt', '\n'.join(summary) + '\n')
        z.writestr('batch_config.json', json.dumps(cfg, ensure_ascii=False, indent=1))
    return Response(content=buf.getvalue(), media_type='application/zip',
                    headers={'Content-Disposition': 'attachment; filename="meme3d_batch.zip"'})


if __name__ == '__main__':
    import threading
    import webbrowser
    import uvicorn
    port = int(os.environ.get('MEME3D_PORT', '8000'))
    print('meme3d Studio  ->  http://127.0.0.1:%d' % port, flush=True)
    if os.environ.get('MEME3D_NO_BROWSER') != '1':
        threading.Timer(1.2, lambda: webbrowser.open('http://127.0.0.1:%d' % port)).start()
    uvicorn.run(app, host='127.0.0.1', port=port, log_level='warning')
