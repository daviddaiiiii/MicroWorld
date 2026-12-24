"""Read-only access to the slide identity, active selection and prompt records."""
import json
from pathlib import Path


def read_json(path, default=None):
    return json.loads(Path(path).read_text()) if Path(path).exists() else default


class SlideRecords:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()

    def slide_dir(self, sid):
        if len(sid) != 64 or any(c not in '0123456789abcdef' for c in sid):
            raise ValueError('Invalid slide identifier')
        return self.root / 'slides' / sid

    def meta(self, sid):
        value = read_json(self.slide_dir(sid) / 'manifest.json')
        if value is None:
            raise FileNotFoundError('Slide not found')
        return value

    def state(self):
        return read_json(self.root / 'session.json', {'active_slide_id': None})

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
