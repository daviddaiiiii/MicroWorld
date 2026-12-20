"""Local slide records, bounded image reads, and immutable visual prompts."""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import shutil
import threading
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path

import openslide
from openslide.deepzoom import DeepZoomGenerator
from settings import SERVER_MODE, SETTINGS
from PIL import Image, ImageCms
from defusedxml import ElementTree


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(8 * 1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temp.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    os.replace(temp, path)


def read_json(path, default=None):
    return json.loads(Path(path).read_text()) if Path(path).exists() else default


def jpeg(image):
    out = io.BytesIO()
    image.convert('RGB').save(out, 'JPEG', quality=90, icc_profile=image.info.get('icc_profile'))
    return out.getvalue()


class Store:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        for name in ('slides', 'prompts', 'incoming'):
            (self.root / name).mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.handles = OrderedDict()
        self.tile_cache = OrderedDict()
        self.cache_bytes = 0
        self.warming = set()
        self.cache_limit = int(SETTINGS.get("tile_cache_mib", 256 if SERVER_MODE else 64)) * 1024 * 1024

    def slide_dir(self, sid):
        if len(sid) != 64 or any(c not in '0123456789abcdef' for c in sid):
            raise ValueError('Invalid slide identifier')
        return self.root / 'slides' / sid

    def meta(self, sid):
        value = read_json(self.slide_dir(sid) / 'manifest.json')
        if value is None:
            raise FileNotFoundError('Slide not found')
        return value

    def catalog(self):
        return [read_json(p) for p in sorted((self.root / 'slides').glob('*/manifest.json'))]

    def ingest(self, source, name=None, provenance=None, adopt=False):
        source = Path(source).resolve()
        before = source.stat()
        sid = digest(source)
        with self.lock:
            folder = self.slide_dir(sid)
            if (folder / 'manifest.json').exists():
                meta = self.meta(sid)
                if adopt and (provenance or {}).get('import_method') == 'server_file_picker':
                    stat = source.stat()
                    fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
                    if any(getattr(before, k) != getattr(stat, k) for k in fields):
                        raise ValueError('Slide changed during import. Select the file again.')
                    # Keep original import provenance and all slide-ID-bound evidence.
                    meta['name'] = name or source.name
                    if (meta['provenance'].get('import_method') == 'server_file_picker'
                            or not Path(meta['source_file']).is_file()):
                        meta.update(source_file=str(source), source_mtime_ns=stat.st_mtime_ns,
                                    byte_size=stat.st_size)
                        cached = self.handles.pop(sid, None)
                        if cached:
                            cached[0].close()
                    meta['last_server_selection'] = provenance
                    write_json(folder / 'manifest.json', meta)
                return meta
            # Inspect before retaining a second copy. Unsupported WSI formats fail explicitly.
            slide = self.open_file(source)
            try:
                props = dict(slide.properties)
                width, height = slide.dimensions
                levels = [list(x) for x in slide.level_dimensions]
                downsamples = list(slide.level_downsamples)
                preview = self.srgb(slide.get_thumbnail((1000, 1000)), slide)
                mpp = []
                for key in ('openslide.mpp-x', 'openslide.mpp-y'):
                    try:
                        val = float(props[key])
                        mpp.append(val if math.isfinite(val) and val > 0 else None)
                    except (ValueError, KeyError):
                        mpp.append(None)
                folder.mkdir(parents=True, exist_ok=True)
                target = source if adopt else folder / ('source' + source.suffix.lower())
                if not adopt:
                    shutil.copyfile(source, target)
                    if digest(target) != sid:
                        raise ValueError('Retained source checksum mismatch')
                stat = target.stat()
                meta = dict(schema_version=1, id=sid, sha256=sid,
                            name=name or source.name, source_kind='virtual_slide',
                            created_at=now(), source_file=str(target), byte_size=stat.st_size,
                            source_mtime_ns=stat.st_mtime_ns, width=width, height=height,
                            levels=levels, level_downsamples=downsamples, mpp=mpp,
                            properties=props, parser='OpenSlide',
                            parser_version=openslide.__version__,
                            native_version=openslide.__library_version__,
                            provenance=provenance or {}, pinned=True,
                            qc_status='WAITING_USER', analysis_status='not_run')
                (folder / 'overview.jpg').write_bytes(jpeg(preview))
                write_json(folder / 'manifest.json', meta)
                return meta
            finally:
                slide.close()

    @staticmethod
    def open_file(path):
        try:
            return openslide.OpenSlide(str(path))
        except openslide.OpenSlideUnsupportedFormatError:
            # Ordinary images are useful too, but never decode an arbitrary huge TIFF.
            if path.suffix.lower() not in {'.png', '.jpg', '.jpeg'}:
                raise ValueError('Unsupported slide. Use an OpenSlide-compatible WSI or a JPEG/PNG image.')
            with Image.open(path) as im:
                if im.width * im.height > 40_000_000:
                    raise ValueError('Flat image exceeds 40 megapixels; use a pyramidal WSI.')
            return openslide.ImageSlide(str(path))

    @staticmethod
    def srgb(image, slide):
        image = image.convert('RGB')
        if slide.color_profile:
            image = ImageCms.profileToProfile(image, slide.color_profile,
                                             ImageCms.createProfile('sRGB'), outputMode='RGB')
        return image

    def handle(self, sid):
        meta = self.meta(sid)
        stat = Path(meta['source_file']).stat()
        if stat.st_size != meta['byte_size'] or stat.st_mtime_ns != meta['source_mtime_ns']:
            raise ValueError('Source file changed; import it again as a new version.')
        if sid not in self.handles:
            slide = self.open_file(Path(meta['source_file']))
            if isinstance(slide, openslide.OpenSlide):
                slide.set_cache(openslide.OpenSlideCache(64 * 1024 * 1024))
            self.handles[sid] = (slide, DeepZoomGenerator(slide, tile_size=254, overlap=1))
        self.handles.move_to_end(sid)
        while len(self.handles) > 2:
            _, (old, _) = self.handles.popitem(last=False)
            old.close()
        return self.handles[sid]

    def dzi(self, sid):
        with self.lock:
            return self.handle(sid)[1].get_dzi('jpeg')

    def tile(self, sid, level, col, row):
        key = (sid, level, col, row)
        with self.lock:
            slide, dz = self.handle(sid)
            if key in self.tile_cache:
                self.tile_cache.move_to_end(key)
                return self.tile_cache[key]
            data = jpeg(self.srgb(dz.get_tile(level, (col, row)), slide))
            self.tile_cache[key] = data
            self.cache_bytes += len(data)
            while self.cache_bytes > self.cache_limit:
                self.cache_bytes -= len(self.tile_cache.popitem(last=False)[1])
            return data

    def warm_overview(self, sid):
        """Fill the bounded memory cache for overview levels in a background thread."""
        with self.lock:
            if sid in self.warming: return
            self.warming.add(sid)
        def work():
            try:
                with self.lock:
                    dz = self.handle(sid)[1]
                    levels = [(i, dz.level_tiles[i]) for i, size in enumerate(dz.level_dimensions)
                              if max(size) <= 2048]
                for level, (cols, rows) in levels:
                    for row in range(rows):
                        for col in range(cols): self.tile(sid, level, col, row)
            finally:
                with self.lock: self.warming.discard(sid)
        threading.Thread(target=work, daemon=True).start()

    def bounds(self, sid, bounds):
        if not isinstance(bounds, list) or len(bounds) != 4:
            raise ValueError('bounds must be [x, y, width, height] in level-0 pixels')
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in bounds):
            raise ValueError('Bounds must be finite numbers')
        x, y, w, h = bounds
        meta = self.meta(sid)
        if x < 0 or y < 0 or w < 1 or h < 1 or x+w > meta['width'] or y+h > meta['height']:
            raise ValueError('Region is outside the slide')
        x1, y1 = math.floor(x), math.floor(y)
        return [x1, y1, math.ceil(x+w)-x1, math.ceil(y+h)-y1]

    def region(self, sid, bounds, max_size=1600):
        bounds = self.bounds(sid, bounds)
        if isinstance(max_size, bool) or not isinstance(max_size, int) or not 64 <= max_size <= 2048:
            raise ValueError('max_size must be an integer from 64 to 2048')
        x, y, w, h = bounds
        scale = max(1, w/max_size, h/max_size)
        output = (max(1, round(w/scale)), max(1, round(h/scale)))
        with self.lock:
            slide, _ = self.handle(sid)
            level = slide.get_best_level_for_downsample(scale)
            down = slide.level_downsamples[level]
            read_size = (math.ceil(w/down), math.ceil(h/down))
            if read_size[0] * read_size[1] > 32_000_000:
                raise ValueError('No suitable pyramid level for this region; request a smaller area.')
            raw = slide.read_region((x, y), level, read_size)
            bg = Image.new('RGB', raw.size, 'white')
            bg.paste(raw, mask=raw.getchannel('A'))
            im = self.srgb(bg, slide).resize(output, Image.Resampling.LANCZOS,
                                             box=(0, 0, w/down, h/down))
        mpp = self.meta(sid)['mpp']
        info = dict(bounds_level0=bounds, output_size=list(output), source_level=level,
                    effective_mpp=[mpp[0]*w/output[0] if mpp[0] else None,
                                   mpp[1]*h/output[1] if mpp[1] else None],
                    color_policy='embedded ICC to sRGB when present; otherwise source RGB')
        return jpeg(im), info

    def state(self):
        return read_json(self.root / 'session.json', {'active_slide_id': None})

    def activate(self, sid):
        self.meta(sid)
        with self.lock:
            write_json(self.root / 'session.json', {'active_slide_id': sid})
        return self.state()

    def viewport(self, sid, actor, bounds=None):
        if actor not in {'user', 'agent'}:
            raise ValueError('Unknown viewport owner')
        path = self.slide_dir(sid) / (actor + '-viewport.json')
        with self.lock:
            if bounds is not None:
                record = dict(slide_id=sid, actor=actor, bounds_level0=self.bounds(sid, bounds), updated_at=now())
                write_json(path, record)
                # Only agent navigation is retained as a replayable exploration log.
                if actor == 'agent':
                    with (self.slide_dir(sid) / 'navigation.jsonl').open('a') as f:
                        f.write(json.dumps(record) + '\n')
            return read_json(path)

    def freeze(self, sid, bounds, actor='user', note=''):
        if actor not in {'user', 'agent'}:
            raise ValueError('Unknown prompt owner')
        if actor == 'agent' and note:
            raise PermissionError('Agent selections are acquisition geometry only; pathology notes require verified model inference')
        if not isinstance(note, str) or len(note) > 4000:
            raise ValueError('Note must be text under 4000 characters')
        with self.lock:
            meta = self.meta(sid)
            record = dict(schema_version=1, id=uuid.uuid4().hex, slide_id=sid,
                          source_kind='virtual_slide', source_sha256=sid,
                          created_at=now(), actor=actor, note=note,
                          selection_cleared=bounds is None, qc_status='WAITING_USER',
                          analysis_status='not_run', provenance=meta['provenance'])
            if actor == 'agent':
                record.update(artifact_role='acquisition_input',pathology_result_allowed=False)
            if bounds is not None:
                image, info = self.region(sid, bounds)
                record.update(info)
                record['image_sha256'] = hashlib.sha256(image).hexdigest()
            folder = self.root / 'prompts' / record['id']
            folder.mkdir()
            if bounds is not None:
                (folder / 'roi.jpg').write_bytes(image)
                shutil.copyfile(self.slide_dir(sid) / 'overview.jpg', folder / 'overview.jpg')
            write_json(folder / 'prompt.json', record)
            write_json(self.slide_dir(sid) / (actor + '-selection.json'), {'id': record['id']})
            return record

    def prompt(self, pid):
        if len(pid) != 32 or any(c not in '0123456789abcdef' for c in pid):
            raise ValueError('Invalid prompt identifier')
        record = read_json(self.root / 'prompts' / pid / 'prompt.json')
        if record is None:
            raise FileNotFoundError('Prompt not found')
        return record

    def latest(self):
        sid = self.state()['active_slide_id']
        if not sid:
            return {'selection_cleared': True, 'reason': 'No active slide'}
        pointer = read_json(self.slide_dir(sid) / 'user-selection.json')
        return self.prompt(pointer['id']) if pointer else {'slide_id': sid, 'selection_cleared': True}

    def history(self, sid):
        self.meta(sid)
        return sorted([p for file in (self.root/'prompts').glob('*/prompt.json')
                       if (p := read_json(file))['slide_id'] == sid], key=lambda p: p['created_at'], reverse=True)

    def annotations(self, sid):
        self.meta(sid)
        return read_json(self.slide_dir(sid) / 'annotations.json', {'layers': []})

    def import_asap(self, sid, source):
        self.meta(sid)
        source = Path(source)
        if source.stat().st_size > 20_000_000:
            raise ValueError('Annotation file too large')
        tree = ElementTree.parse(source)
        polygons = []
        for ann in tree.findall('.//Annotation'):
            coords = sorted(ann.findall('./Coordinates/Coordinate'), key=lambda c: int(c.get('Order', '0')))
            points = [[float(c.attrib['X']), float(c.attrib['Y'])] for c in coords]
            if len(points) < 3 or any(not math.isfinite(v) for p in points for v in p):
                raise ValueError('Invalid annotation polygon')
            polygons.append({'name': ann.get('Name'), 'label': ann.get('PartOfGroup'),
                             'color': ann.get('Color', '#ed9c56'), 'points': points})
        sha = digest(source)
        layer = dict(id=sha, kind='dataset_annotation', source_sha256=sha,
                     slide_sha256=sid, source_name=source.name, polygons=polygons,
                     interpretation='Supplied dataset annotations, not agent predictions')
        with self.lock:
            existing = self.annotations(sid)
            if not any(x['id'] == sha for x in existing['layers']):
                existing['layers'].append(layer)
                shutil.copyfile(source, self.slide_dir(sid) / (sha + '.xml'))
                write_json(self.slide_dir(sid) / 'annotations.json', existing)
        return layer
