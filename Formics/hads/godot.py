"""Run a Godot project in a locked box: find script errors, take pictures, play it by script, turn single things around.

The engine is the one the operator added in Tools. It gets a copy of the project and runs in a fresh AppContainer (lowbox.py):
no network, no access to the operator's files, limited memory and time. For pictures it runs on a desktop of its own, so that no
window appears and the mouse stays free. For Try it the same box opens a normal window."""
import contextlib
import ctypes
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import capabilities
from .workspace import digest, git, require

NO_ENGINE = 'No Godot engine is added to this project yet. Add it in Tools, or ask for it with hads_tool_request'
MAX_FILES, MAX_BYTES, GB = 4000, 512*1024**2, 1024**3
NOISE = re.compile(r"user://|shader cache|Vulkan (?:loader|validation)|OpenXR|leaked at exit|ObjectDB instances|resources still in use|RID allocations|Pages in use exist|BUG: Unreferenced|WASAPI|audio driver|dummy", re.I)

# Runs instead of the game's own main loop. It loads the scene, holds keys, runs the lead's script and saves pictures.
PROBE = r'''extends SceneTree
var job: Dictionary
var frame := 0
func _initialize() -> void:
	job = JSON.parse_string(FileAccess.get_file_as_string("res://formics_job.json"))
	go()
func done(what: Dictionary) -> void:
	print("FORMICS-RESULT " + JSON.stringify(what))
	quit()
func wait_frames(n: int) -> void:
	for i in n:
		await process_frame
func press(k: String, down: bool) -> void:
	var e := InputEventKey.new()
	if InputMap.has_action(k):
		# As a real key where it has one, so that code that listens for key events hears it too.
		for one in InputMap.action_get_events(k):
			if one is InputEventKey: e = one.duplicate()
		if e.physical_keycode == 0 and e.keycode == 0:
			if down: Input.action_press(k)
			else: Input.action_release(k)
			return
	else: e.physical_keycode = OS.find_keycode_from_string(k)
	if e.physical_keycode == 0: e.physical_keycode = e.keycode
	if e.keycode == 0: e.keycode = e.physical_keycode
	e.echo = false
	e.pressed = down
	Input.parse_input_event(e)
var finished := false
func finish() -> void:
	finished = true
func shot(path: String) -> void:
	RenderingServer.render_loop_enabled = true
	await wait_frames(3)
	await RenderingServer.frame_post_draw
	root.get_texture().get_image().save_png(path)
func strip(n: int, over: float) -> void:
	RenderingServer.render_loop_enabled = true
	var across := 2 if n < 5 else 3
	var cell := Vector2i(root.size.x / across, root.size.y / across)
	var all := Image.create(cell.x * across, cell.y * int(ceil(n / float(across))), false, Image.FORMAT_RGB8)
	await wait_frames(3)
	for i in n:
		await RenderingServer.frame_post_draw
		var im := root.get_texture().get_image()
		im.convert(Image.FORMAT_RGB8)
		im.resize(cell.x, cell.y, Image.INTERPOLATE_LANCZOS)
		all.blit_rect(im, Rect2i(Vector2i.ZERO, cell), Vector2i(i % across * cell.x, int(i / float(across)) * cell.y))
		if i < n - 1: await wait_frames(max(1, int(over * 60.0 / (n - 1))))
	all.save_png(job.out)
# Real time, as on the screen of the user. Every slow frame is noted with what came into the game just before it.
var fresh: Array = []
func pipelines() -> int:
	var n := 0
	for k in ["MESH", "SURFACE", "DRAW", "SPECIALIZATION", "CANVAS"]:
		var name_: String = "PIPELINE_COMPILATIONS_" + k
		if ClassDB.class_has_integer_constant("Performance", name_):
			n += int(Performance.get_monitor(ClassDB.class_get_integer_constant("Performance", name_)))
	return n
func smooth(over: float) -> void:
	RenderingServer.render_loop_enabled = true
	Engine.max_fps = 120
	node_added.connect(func(n: Node) -> void: fresh.append(str(n.get_script().get_global_name()) if n.get_script() != null and str(n.get_script().get_global_name()) != "" else n.get_class()))
	var start := Time.get_ticks_usec()
	var before := start
	var made_ := pipelines()
	var times := PackedFloat32Array()
	var slow: Array = []
	while not finished and Time.get_ticks_usec() - start < over * 1000000.0:
		await process_frame
		var now := Time.get_ticks_usec()
		var ms := (now - before) / 1000.0
		var built := pipelines()
		times.append(ms)
		if ms > 25.0:
			var names := {}
			for f in fresh: names[f] = names.get(f, 0) + 1
			slow.append({"at": snappedf((now - start) / 1000000.0, 0.1), "ms": snappedf(ms, 1), "new": names, "materials_prepared": built - made_})
		fresh.clear()
		made_ = built
		before = now
	var order := times.duplicate()
	order.sort()
	var worst := slow.duplicate()
	worst.sort_custom(func(a, b) -> bool: return a.ms > b.ms)
	done({"seconds": snappedf((before - start) / 1000000.0, 0.1), "frames": times.size(), "usual_ms": snappedf(order[order.size() / 2], 0.1) if order.size() else 0, "slow_frames": slow.size(), "worst": worst.slice(0, 12)})
func boxes(n: Node, all: Array) -> void:
	if n is VisualInstance3D and n.is_visible_in_tree() and not n is Light3D and not n is ReflectionProbe and not n is VoxelGI and not n is FogVolume:
		var b: AABB = n.global_transform * n.get_aabb()
		if b.size.length() > 0.0001 and b.size.length() < 5000.0: all.append(b)
	for c in n.get_children(): boxes(c, all)
func made(source: String) -> Object:
	var g := GDScript.new()
	g.source_code = source
	return g.new() if g.reload() == OK else null
func go() -> void:
	if job.kind == "thing": await thing()
	else: await game()
func game() -> void:
	var packed = load(job.scene)
	if packed == null: return done({"problem": "The scene " + job.scene + " can not be loaded"})
	var scene: Node = packed.instantiate()
	root.add_child(scene)
	current_scene = scene
	await wait_frames(4)
	var helper: Object = null
	if job.play != "":
		var body := ""
		for l in job.play.split("\n"): body += "\t" + l + "\n"
		helper = made("extends RefCounted\nfunc play(game: Node, tree: SceneTree, probe) -> void:\n" + body)
		if helper == null: return done({"problem": "The script in play has an error"})
		helper.play(scene, self, self)
	for k in job.keys: press(k, true)
	if job.kind == "smooth":
		await smooth(float(job.seconds))
		return
	var total := int(float(job.seconds) * 60.0)
	RenderingServer.render_loop_enabled = total < 90
	var frames := 0
	for i in total:
		if finished: break
		frames += 1
		if i == total - 60: RenderingServer.render_loop_enabled = true
		await process_frame
	RenderingServer.render_loop_enabled = true
	if job.has("strip"): await strip(int(job.strip.pictures), float(job.strip.seconds))
	else: await shot(job.out)
	var points := int(Performance.get_monitor(Performance.RENDER_TOTAL_PRIMITIVES_IN_FRAME))
	done({"seconds": snappedf(frames / 60.0, 0.1), "triangles_drawn": points, "nodes": get_node_count(), "scene": current_scene.name if current_scene else ""})
func thing() -> void:
	var node: Node = null
	if job.node.begins_with("res://"):
		var r = load(job.node)
		if r is PackedScene: node = r.instantiate()
		elif r is Script:
			var o: Variant = r.new() if r.can_instantiate() else null
			if o is Node: node = o
		elif r is Mesh:
			node = MeshInstance3D.new()
			node.mesh = r
	else:
		var body := ""
		for l in job.node.split("\n"): body += "\t" + l + "\n"
		var helper = made("extends RefCounted\nfunc make() -> Node:\n" + body)
		var got: Variant = helper.make() if helper != null else null
		if got is Node: node = got
	if node == null: return done({"problem": "node gave nothing to show"})
	var stand := Node3D.new()
	root.add_child(stand)
	stand.add_child(node)
	await wait_frames(8)
	var all: Array = []
	boxes(node, all)
	if all.is_empty(): return done({"problem": "There is nothing 3D to see in this node"})
	var box: AABB = all[0]
	for b in all: box = box.merge(b)
	for c in node.find_children("*", "Camera3D", true, false): c.current = false
	var world := WorldEnvironment.new()
	var env := Environment.new()
	env.background_mode = Environment.BG_COLOR
	env.background_color = Color(0.13, 0.13, 0.14)
	env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	env.ambient_light_color = Color(1, 1, 1)
	env.ambient_light_energy = 0.36
	env.tonemap_mode = Environment.TONE_MAPPER_LINEAR
	world.environment = env
	root.add_child(world)
	for d in [[Vector3(-42, -140, 0), 0.62, Color(1, 0.98, 0.95)], [Vector3(-18, 50, 0), 0.1, Color(0.9, 0.95, 1)]]:
		var l := DirectionalLight3D.new()
		l.rotation_degrees = d[0]
		l.light_energy = d[1]
		l.light_color = d[2]
		l.shadow_enabled = d[1] > 0.5
		root.add_child(l)
	var middle := box.get_center()
	var radius: float = maxf(0.01, box.size.length() * 0.5)
	var floor_ := MeshInstance3D.new()
	var disc := CylinderMesh.new()
	disc.top_radius = radius * 1.5
	disc.bottom_radius = disc.top_radius
	disc.height = radius * 0.02
	floor_.mesh = disc
	var m := StandardMaterial3D.new()
	m.albedo_color = Color(0.2, 0.2, 0.215)
	floor_.material_override = m
	floor_.position = Vector3(middle.x, box.position.y - radius * 0.011, middle.z)
	root.add_child(floor_)
	var cam := Camera3D.new()
	cam.fov = 30
	cam.near = radius * 0.02
	cam.far = radius * 40.0
	root.add_child(cam)
	cam.current = true
	var away := radius / sin(deg_to_rad(15.0)) * 1.06
	var turns := int(job.turns)
	var size := root.size
	var sheet: Image = null
	var cw := 0
	var ch := 0
	for i in max(1, turns):
		var a: float = deg_to_rad(208.0) + TAU * i / maxf(1.0, turns)
		cam.position = middle + Vector3(sin(a) * cos(0.3), sin(0.3), cos(a) * cos(0.3)) * away
		cam.look_at(middle)
		await wait_frames(6 if i == 0 else 2)
		await RenderingServer.frame_post_draw
		var im := root.get_texture().get_image()
		im.convert(Image.FORMAT_RGB8)
		if i == 0:
			im.save_png(job.out)
			cw = int(size.x / 2.0)
			ch = int(size.y / 2.0)
			if turns > 1: sheet = Image.create(cw * int(job.across), ch * int(ceil(turns / float(job.across))), false, Image.FORMAT_RGB8)
		if sheet != null:
			im.resize(cw, ch, Image.INTERPOLATE_LANCZOS)
			sheet.blit_rect(im, Rect2i(0, 0, cw, ch), Vector2i(i % int(job.across) * cw, int(i / float(job.across)) * ch))
	if sheet != null: sheet.save_png(job.sheet)
	done({"size": [snappedf(box.size.x, 0.01), snappedf(box.size.y, 0.01), snappedf(box.size.z, 0.01)], "nodes": node.find_children("*", "", true, false).size() + 1})
'''


# ---------------------------------------------------------------- engine and files

def engine(s):
    """The enrolled Godot 4 engine, checked against the file that was added."""
    health = capabilities.health(s)
    found = [e for k, e in capabilities.view(s)['enrolled'].items() if e.get('kind') == 'engine' and e.get('family') == 'godot']
    require(found, NO_ENGINE)
    good = [e for e in found if health.get(e.get('id')) not in ('missing', 'changed') and Path(e['path']).is_file()]
    require(good, 'The Godot engine of this project is gone or was changed. Add it again in Tools')
    best = max(good, key=lambda e: str(e.get('version') or ''))
    require(str(best.get('version') or '4').startswith('4'), 'Formics needs Godot 4')
    path = Path(best['path'])
    if '_console' in path.stem:                          # the console program only starts the real one
        plain = path.with_name(path.name.replace('_console', '').replace('.console', ''))
        path = plain if plain.is_file() else path
    return best, path


def root_of(s):
    """The folder of project.godot inside the project ('' or 'game/'), or None when this is no Godot project."""
    found = sorted((t['path'] for t in s['tasks'].values() if t['status'] != 'cancelled' and t['path'].rsplit('/', 1)[-1] == 'project.godot'), key=len)
    return found[0][:-len('project.godot')] if found else None


def is_godot(s):
    return root_of(s) is not None


def copy(store, s, dest):
    """The project as it is now, with the waiting versions of files in place. Returns {task: version}."""
    from . import looks
    prefix, repo, used = root_of(s), Path(s['binding']['repo']), {}
    require(prefix is not None, 'There is no project.godot in the plan')
    read = looks.reader(store, s, used)
    listed = {p for p in git(repo, 'ls-files', '-z', '--cached', '--others', '--exclude-standard').split('\0') if p.startswith(prefix)}
    listed |= {t['path'] for t in s['tasks'].values() if t['status'] != 'cancelled' and t['path'].startswith(prefix)}
    require(len(listed) <= MAX_FILES, f'The project has more than {MAX_FILES} files')
    total = 0
    for name in sorted(listed):
        inside = name[len(prefix):]
        if inside.startswith(('.godot/', '.git', '.mcp', '.claude', '.codex')) or any(p.startswith('.') and p != '.gdignore' for p in inside.split('/')):
            continue
        raw = read(name) if re.fullmatch(r'[\w./-]+', name) else None
        if raw is None:
            source = repo/name
            if not source.is_file() or source.is_symlink():
                continue
            raw = source.read_bytes()
        total += len(raw)
        require(total <= MAX_BYTES, 'The project is too large to run here')
        target = dest/inside
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    require((dest/'project.godot').is_file(), 'project.godot is not written yet')
    return used


def main_scene(folder):
    m = re.search(r'(?m)^run/main_scene\s*=\s*"([^"]+)"', (folder/'project.godot').read_text(encoding='utf8', errors='replace'))
    return m.group(1) if m else ''


# ---------------------------------------------------------------- the locked box

@contextlib.contextmanager
def hidden_desktop():
    """A desktop that is never shown. Windows on it take no focus and can not hold the mouse."""
    from ctypes import wintypes as w
    user, adv = ctypes.WinDLL('user32', use_last_error=True), ctypes.WinDLL('advapi32', use_last_error=True)
    class Attributes(ctypes.Structure):
        _fields_ = [('size', w.DWORD), ('descriptor', ctypes.c_void_p), ('inherit', w.BOOL)]
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [w.LPCWSTR, w.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    user.CreateDesktopW.argtypes, user.CreateDesktopW.restype = [w.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.c_void_p], ctypes.c_void_p
    user.CloseDesktop.argtypes = [ctypes.c_void_p]
    descriptor, name = ctypes.c_void_p(), 'formics-'+os.urandom(6).hex()
    # Everyone and all app containers may use it, also at low integrity. It holds nothing but the game.
    require(adv.ConvertStringSecurityDescriptorToSecurityDescriptorW('D:(A;;GA;;;WD)(A;;GA;;;AC)S:(ML;;NW;;;LW)', 1, ctypes.byref(descriptor), None), 'Windows gave no room to run the game in')
    kernel = ctypes.WinDLL('kernel32')
    kernel.LocalFree.argtypes, kernel.LocalFree.restype = [ctypes.c_void_p], ctypes.c_void_p
    try:
        attributes = Attributes(ctypes.sizeof(Attributes), descriptor, False)
        handle = user.CreateDesktopW(name, None, None, 0, 0x10000000, ctypes.byref(attributes))
    finally:
        kernel.LocalFree(descriptor)
    require(handle, 'Windows gave no room to run the game in')
    try:
        yield 'winsta0\\'+name
    finally:
        user.CloseDesktop(handle)


def box(root, exe, args, desktop, seconds):
    """Run the engine once. Returns (exit code or None after the time limit, its text)."""
    from . import lowbox
    home = root/'out'/'user'
    # The box can not see the folders above its own, so the engine can not make its data folders step by step.
    config = root/'out'/'game'/'project.godot'
    m = re.search(r'(?m)^config/name\s*=\s*"([^"]*)"', config.read_text(encoding='utf8', errors='replace')) if config.is_file() else None
    name = re.sub(r'[\\/:*?"<>|]', '-', m.group(1)).strip(' .') if m else ''
    for place in ('Godot/projects', *(f"Godot/app_userdata/{name or '[unnamed project]'}/{x}" for x in ('logs', 'vulkan', 'shader_cache'))):
        (home/place).mkdir(parents=True, exist_ok=True)
    # Folders can carry a label that keeps boxes from writing, whatever their rights say. This one is for the box alone.
    subprocess.run([os.environ['SystemRoot']+r'\System32\icacls.exe', str(root/'out'), '/setintegritylevel', '(OI)(CI)L', '/T', '/Q'], capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
    # Windows points LOCALAPPDATA of a box at the box's own folder, which it makes in the real place.
    env = dict(APPDATA=str(home), LOCALAPPDATA=str(Path.home()/'AppData'/'Local'), GODOT_SILENCE_ROOT_WARNING='1')
    try:
        code = lowbox.launch(root, [str(exe), *args], env, desktop=desktop, memory=6*GB, seconds=seconds)
    except TimeoutError:
        code = None
    log = root/'diagnostics'
    return code, log.read_text(encoding='utf8', errors='replace') if log.exists() else ''


def errors(text):
    """[dict(text, file, line)] from the engine's own messages, without noise about the locked box."""
    out, lines = [], [re.sub(r'\x1b\[[0-9;]*m', '', x).rstrip() for x in text.splitlines()]
    for i, x in enumerate(lines):
        m = re.match(r'\s*(SCRIPT ERROR|USER ERROR|ERROR|SHADER ERROR|USER SCRIPT ERROR|Parse Error):?\s*(.*)', x)
        if not m or not m.group(2):
            continue
        end = next((k for k in range(i+1, min(i+7, len(lines))) if re.match(r'\s*(\w+ )*(ERROR|WARNING):', lines[k])), i+7)       # its own lines only
        place = next((p for y in lines[i:end] for p in [re.search(r'(res://[^\s:)]+):(\d+)', y)] if p), None)
        near = ' '.join(lines[i:i+2])
        inside = not place and re.match(r'(Condition|Method/function|Parameter|Index) ', m.group(2)) and re.search(r'at: .*\((?:platform|core|servers|drivers|scene|main)/', near)
        if inside or NOISE.search(near) and not place or 'formics_' in (place.group(1) if place else ''):
            continue
        row = dict(text=m.group(2)[:300], **(dict(file=place.group(1)[6:], line=int(place.group(2))) if place else {}))
        if row not in out:
            out.append(row)
    return out[:24]


@contextlib.contextmanager
def prepared(store, s):
    """(root, game folder, engine path, {task: version}) with everything imported once."""
    require(os.name == 'nt', 'Running Godot in the locked box works on Windows only for now')
    _, exe = engine(s)
    root = Path(tempfile.mkdtemp(prefix='formics-godot-'))
    try:
        game = root/'out'/'game'
        game.mkdir(parents=True)
        used = copy(store, s, game)
        yield root, game, exe, used
    finally:
        for _ in range(5):                 # the engine lets go of its files a moment after it ends
            shutil.rmtree(root, ignore_errors=True)
            if not root.exists():
                break
            time.sleep(.2)


def load(root, game, exe, desktop):
    """Import resources and learn the class names, as the editor does on the first start. Returns the messages."""
    code, text = box(root, exe, ['--headless', '--path', str(game), '--import'], desktop, 90)
    require(code is not None, 'Godot did not finish importing the project in 90 seconds')
    return text


def check(store, s):
    """Every script and scene loaded once, and the main scene run for a moment. No picture."""
    from . import run_evidence
    with prepared(store, s) as (root, game, exe, used), hidden_desktop() as desktop:
        first = load(root, game, exe, desktop)
        scripts = [p.relative_to(game).as_posix() for p in sorted(game.rglob('*')) if p.suffix in ('.gd', '.tscn', '.tres', '.gdshader') and '.godot' not in p.parts]
        (game/'formics_job.json').write_text(json.dumps(dict(files=scripts)), encoding='utf8')
        (game/'formics_probe.gd').write_text('extends SceneTree\nfunc _initialize() -> void:\n\tfor f in JSON.parse_string(FileAccess.get_file_as_string("res://formics_job.json")).files:\n'
                                             '\t\tif load("res://" + f) == null: print("ERROR: Can not load the file\\n   at: x (res://" + f + ":1)")\n\tquit()\n', encoding='utf8')
        _, second = box(root, exe, ['--headless', '--path', str(game), '--script', 'res://formics_probe.gd'], desktop, 60)
        scene, third, code = main_scene(game), '', 0
        if scene:
            code, third = box(root, exe, ['--headless', '--path', str(game), '--fixed-fps', '60', '--quit-after', '180'], desktop, 60)
    found = errors('\n'.join((first, second, third)))
    if not scene:
        found.append(dict(text='project.godot has no run/main_scene, so nothing starts', file='project.godot'))
    if code is None:
        found.append(dict(text='The main scene did not get through 3 seconds of play in a minute. It hangs or is far too slow'))
    good = not found
    with store.edit({'godot_check': 'passed' if good else len(found)}, 'lead', acquire=True) as now:
        now['godot_check'] = dict(ok=good, errors=found, files=len(scripts), at=time.time(), versions=used)
        run_evidence.append(now, 'launch', 'passed' if good else 'failed', 'Godot loaded every file and ran the main scene for 3 seconds' if good else f'Godot reported {len(found)} errors',
                            revision=digest(now['snapshot']), source='godot', simulated=False, detail=dict(runtime='godot', files=len(scripts)))
    return dict(ok=good, files=len(scripts), errors=found, main_scene=scene)


def loads(store, s, path):
    """The errors the engine has about one file, also while it waits for a review. Nothing is played and nothing is saved."""
    prefix = root_of(s)
    require(prefix is not None and path.startswith(prefix), 'That file is outside the game')
    here = path[len(prefix):]
    with prepared(store, s) as (root, game, exe, _), hidden_desktop() as desktop:
        first = load(root, game, exe, desktop)
        (game/'formics_probe.gd').write_text('extends SceneTree\nfunc _initialize() -> void:\n\tload('+json.dumps('res://'+here)+')\n\tquit()\n', encoding='utf8')
        code, second = box(root, exe, ['--headless', '--path', str(game), '--script', 'res://formics_probe.gd'], desktop, 60)
    require(code is not None, 'The engine did not finish loading the file')
    return [e for e in errors(first+'\n'+second) if e.get('file') == here]


def run_job(store, s, job, width, height, seconds):
    """Run the probe on the invisible desktop. Returns (result, messages, prints, picture, sheet, used)."""
    with prepared(store, s) as (root, game, exe, used), hidden_desktop() as desktop:
        first = load(root, game, exe, desktop)
        out, sheet = root/'out'/'picture.png', root/'out'/'sheet.png'
        job = dict(job, out=out.as_posix(), sheet=sheet.as_posix(), scene=job.get('scene') or main_scene(game))
        require(job['kind'] == 'thing' or job['scene'], 'project.godot names no main scene. Name one in scene')
        (game/'formics_job.json').write_text(json.dumps(job), encoding='utf8')
        (game/'formics_probe.gd').write_text(PROBE, encoding='utf8')
        code, text = box(root, exe, ['--path', str(game), '--resolution', f'{width}x{height}', '--windowed', *(['--disable-vsync'] if job['kind'] == 'smooth' else ['--fixed-fps', '60']), '--audio-driver', 'Dummy',
                                     '--script', 'res://formics_probe.gd'], desktop, seconds)
        m = re.search(r'FORMICS-RESULT (\{.*\})', text)
        result = json.loads(m.group(1)) if m else {}
        found = errors(first+'\n'+text)
        if code is None:
            result = dict(problem=f'It did not finish in {seconds} seconds. It hangs, or is too slow')
        elif not m:
            result = dict(problem='The game ended before the picture was taken')
        prints = [x for x in text.splitlines() if x.strip() and not x.startswith(('FORMICS-RESULT', 'Godot Engine', 'Vulkan', 'D3D12', 'OpenGL')) and not re.match(r'\s*(at:|ERROR|SCRIPT ERROR|WARNING|USER|GDScript backtrace|\[\d)', x)]
        return (result, found, prints[:60], out.read_bytes() if out.exists() and not result.get('problem') else b'',
                sheet.read_bytes() if sheet.exists() and not result.get('problem') else b'', used)


# ---------------------------------------------------------------- playing it

def play(store, s, ended=None):
    """Open the game in a normal window for the operator, in the same locked box. Saved games stay with Formics."""
    require(os.name == 'nt', 'Open the project in Godot yourself on this system')
    _, exe = engine(s)
    root = store.folder/'previews'/'godot'
    game = root/'out'/'game'
    if game.exists():
        shutil.rmtree(game, ignore_errors=True)
        require(not game.exists() or not any(game.rglob('*.gd')), 'The game is still open. Close it first')
    game.mkdir(parents=True, exist_ok=True)
    copy(store, s, game)
    require(main_scene(game), 'project.godot names no main scene yet')

    def work():
        problem = ''
        try:
            with hidden_desktop() as desktop:
                load(root, game, exe, desktop)
            code, text = box(root, exe, ['--path', str(game)], 'winsta0\\default', None)
            found = errors(text)
            if code not in (0, None) and found:
                problem = found[0]['text']
        except Exception as exc:
            problem = str(exc)[:200]
        if ended:
            ended(problem)
    threading.Thread(target=work, daemon=True).start()


# ---------------------------------------------------------------- the lead's tool

def schema():
    text = lambda n, about: dict(type='string', minLength=1, maxLength=n, description=about)
    side = lambda about: dict(type='integer', minimum=320, maximum=1920, description=about)
    private = dict(type='boolean', description='true for a test that only you need. The user does not see it')
    return dict(
        check=dict(type='boolean', description='true: load every script, scene and shader, run the main scene for 3 seconds, and list the errors with file and line'),
        picture=dict(type='object', additionalProperties=False, required=['title'], description='Run the game and take a picture', properties=dict(
            title=text(100, 'What it shows'), scene=text(160, 'A scene other than the main one, such as res://scenes/shop.tscn'),
            keys=dict(type='array', maxItems=6, items=dict(type='string'), description='Input actions or keys such as W, Space or Shift, held from the start until the picture'),
            play=text(6000, 'GDScript that runs beside the game with game (the scene), tree and probe. It may await. probe.press("jump", true) and probe.press("jump", false) work keys. probe.finish() takes the picture right then. '
                            'print() comes back to you, so use it to read positions, scores and states'),
            seconds=dict(type='number', minimum=0, maximum=600, description='Game time before the picture. It runs faster than real time'),
            strip=dict(type='object', additionalProperties=False, required=['pictures', 'seconds'], description='For movement: several pictures one after the other in one, read from left to right', properties=dict(
                pictures=dict(type='integer', minimum=2, maximum=9), seconds=dict(type='number', minimum=0.2, maximum=60, description='From the first to the last'))),
            width=side('1280 if left out'), height=side('720 if left out'), private=private, asset=text(12, 'The asset this picture is the newest version of'))),
        thing=dict(type='object', additionalProperties=False, required=['title', 'node'], description='One 3D thing by itself, lit and framed, turned around once for the Assets page', properties=dict(
            title=text(100, 'What it is'), node=text(4000, 'A path such as res://scenes/tree.tscn or res://scripts/tree.gd, or GDScript lines that end with return and give a Node3D'),
            asset=text(12, 'The asset it belongs to. The user can then turn it around there'), private=private)),
        smooth=dict(type='object', additionalProperties=False, required=['seconds'], description='Does it stutter? Runs in real time, as on the screen of the user, and lists the slow frames with what came into the game just then', properties=dict(
            seconds=dict(type='number', minimum=2, maximum=110, description='Real seconds. probe.finish() ends it earlier'), scene=text(160, 'A scene other than the main one'),
            keys=dict(type='array', maxItems=6, items=dict(type='string'), description='Held from the start'), play=text(6000, 'As in picture. Lead it to the busy moments: something new appears, many things at once, the end'))))


TURNS, ACROSS = 24, 6


def lead(store, s, args):
    """The hads_godot tool."""
    from . import catalog, design, looks, succession
    from .run_limits import limits
    from .store import uid
    require(isinstance(args, dict) and len(args) == 1 and set(args) <= set(schema()), 'Use one of check, picture, thing and smooth')
    require(limits(s).get('pictures'), 'The user has not allowed Formics to run code for pictures yet: Settings, Approvals, Take pictures of code')
    (what, a), = args.items()
    if what == 'check':
        require(a is True, 'Use check: true')
        out = check(store, s)
        return dict(out, note='Every file loads and the main scene runs. That does not mean it plays well: take pictures and play it by script.' if out['ok'] else
                    'Repair the files named here with hads_amend. One broken script often causes several of these.')
    shape = schema()[what]
    require(isinstance(a, dict) and set(shape['required']) <= set(a) <= set(shape['properties']), what+' needs '+' and '.join(shape['required']))
    if what == 'smooth':
        require(type(a['seconds']) in (int, float) and 2 <= a['seconds'] <= 110 and isinstance(a.get('keys', []), list), 'seconds: 2-110')
        result, found, prints, _, _, _ = run_job(store, s, dict(kind='smooth', scene=a.get('scene', ''), node='', play=a.get('play', ''), keys=a.get('keys', []), seconds=a['seconds']), 1920, 1080, int(a['seconds'])+45)
        if result.get('problem'):
            return dict(ok=False, problem=result['problem'], errors=found, printed=prints)
        good = result['slow_frames'] <= max(2, result['seconds']/20) and all(w['ms'] < 60 for w in result['worst'])
        return dict(result, ok=good, errors=found, printed=prints, note='It runs smoothly on this PC.' if good else
                    'The user sees these as stutters. usual_ms is a normal frame, up to 16 is smooth. New things in new mean that they are built in that very moment: build their meshes and materials once at the start, '
                    'behind a loading picture or a few in each frame, keep them, and only show or copy them later. materials_prepared above 0 means a material is seen for the first time: show each one once at the start.')
    title = str(a['title']).strip()
    require(0 < len(title) <= 100, 'title: 1-100 characters')
    design.check_text(title, 'title')
    if a.get('asset'):
        require(catalog.rows(store, [catalog.number(a['asset'])]), 'No asset '+str(a['asset']))
    keys, seconds = a.get('keys', []), a.get('seconds', 1)
    require(isinstance(keys, list) and all(isinstance(k, str) and 0 < len(k) <= 40 for k in keys) and type(seconds) in (int, float) and 0 <= seconds <= 600, 'keys: names, seconds: 0-600')
    width, height = (640, 480) if what == 'thing' else (a.get('width', 1280), a.get('height', 720))
    require(all(type(v) is int and 320 <= v <= 1920 for v in (width, height)), 'Use 320 to 1920 pixels')
    strip = a.get('strip')
    if strip is not None:
        require(isinstance(strip, dict) and set(strip) == {'pictures', 'seconds'} and type(strip['pictures']) is int and 2 <= strip['pictures'] <= 9
                and type(strip['seconds']) in (int, float) and .2 <= strip['seconds'] <= 60, 'strip: pictures 2-9 and seconds 0.2-60')
    spin = what == 'thing' and bool(a.get('asset')) and not a.get('private')
    job = dict(kind='thing' if what == 'thing' else 'game', scene=a.get('scene', ''), node=a.get('node', ''), play=a.get('play', ''), keys=keys, seconds=seconds, turns=TURNS if spin else 1, across=ACROSS, **({'strip': strip} if strip else {}))
    result, found, prints, png, sheet, used = run_job(store, s, job, width, height, int(90+seconds/4))
    say = {k: v for k, v in dict(errors=found, printed=prints, **{k: v for k, v in result.items() if k != 'problem'}).items() if v or v == 0}
    if result.get('problem') or not png:
        return dict(say, ok=False, problem=result.get('problem') or 'No picture came out of it', note='No picture was kept.')
    if strip:
        across = 2 if strip['pictures'] < 5 else 3
        width, height = width//across*across, height//across*-(-strip['pictures']//across)
    key, row = uid()[:12], dict(title=title, png=store.put(png), width=width, height=height, stages=used, section='', created=time.time())
    row.update(id=key, **({'private': True} if a.get('private') else {}))
    turn = dict(spin=store.put(sheet), turns=TURNS, across=ACROSS) if spin and sheet else None
    with store.edit({'picture': key, 'engine': 'godot', **({'asset': a['asset']} if a.get('asset') else {})}, 'lead', acquire=True) as now:
        require(succession.epoch(now) == succession.epoch(s), 'Lead changed')
        if what == 'picture' or a.get('private'):
            looks.keep_picture(now, row)
        if a.get('asset') and not a.get('private'):
            catalog.built(store, a['asset'], row['png'], title, turn or (dict(view=1) if what == 'picture' else None))
    return dict(say, ok=not found, picture=key, title=title, _images=[png],
                note=('Only you see this one.' if a.get('private') else 'It is the newest version of that asset now, and the user can turn it around.' if turn else 'The user sees it in Reviews.')
                + ' Look at it closely: is anything missing, too dark, floating or cut off?')


def summary(s):
    """For hads_status, only in Godot projects."""
    if not is_godot(s):
        return {}
    try:
        e, _ = engine(s)
        found = f"{e.get('name') or 'Godot'} {e.get('version') or ''}".strip()
    except ValueError as exc:
        found = str(exc)
    last = s.get('godot_check')
    stale = bool(last) and any(s['tasks'].get(k, {}).get('stage') != v for k, v in last.get('versions', {}).items())
    return dict(engine=found, checked='never. Use hads_godot check after files were written' if not last else 'out of date, files changed since' if stale else
                'fine' if last['ok'] else f"{len(last['errors'])} errors", **({'errors': last['errors'][:6]} if last and not last['ok'] and not stale else {}))


# ---------------------------------------------------------------- sounds

def capture(store, s, play_, seconds):
    """Samples from -1 to 1, one channel, at sounds.RATE, of what a script plays. The engine writes them like a film."""
    import io
    import struct
    import wave
    from .sounds import RATE
    with prepared(store, s) as (root, game, exe, used), hidden_desktop() as desktop:
        load(root, game, exe, desktop)
        film = root/'out'/'film'
        film.mkdir()
        body = ''.join('\t'+x+'\n' for x in play_.splitlines())
        (game/'formics_probe.gd').write_text('extends SceneTree\nfunc _initialize() -> void:\n\tgo()\nfunc go() -> void:\n\tvar stage := Node3D.new()\n\troot.add_child(stage)\n'
                                             '\tvar ear := AudioListener3D.new()\n\tstage.add_child(ear)\n\tear.make_current()\n\tawait process_frame\n\tplay(stage, self)\n\tfor i in '+str(int(seconds*20))
                                             + ':\n\t\tawait process_frame\n\tprint("FORMICS-RESULT {}")\n\tquit()\nfunc play(stage: Node3D, tree: SceneTree) -> void:\n'+body, encoding='utf8')
        code, text = box(root, exe, ['--path', str(game), '--resolution', '64x64', '--windowed', '--fixed-fps', '20', '--write-movie', (film/'f.png').as_posix(), '--script', 'res://formics_probe.gd'], desktop, 60+int(seconds))
        found = errors(text)
        require('FORMICS-RESULT' in text, 'The script stopped: '+(found[0]['text'] if found else 'it did not finish'))
        sound = next(iter(film.glob('*.wav')), None)
        require(sound, 'The engine wrote no sound')
        raw = sound.read_bytes()
    with wave.open(io.BytesIO(raw)) as w:
        n, width, rate, data = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.readframes(w.getnframes())
    size, top = {2: ('h', 32768), 4: ('i', 2147483648)}[width]
    values = struct.unpack(f'<{len(data)//width}{size}', data)
    mono = [sum(values[i:i+n])/n/top for i in range(0, len(values)-n+1, n)]
    step, count = rate/RATE, int(len(mono)*RATE/rate)
    out = []
    for i in range(min(count, int(seconds*RATE))):
        at = i*step
        k = int(at)
        out.append(mono[k]+(mono[min(k+1, len(mono)-1)]-mono[k])*(at-k))
    return out or [0.0]


# ---------------------------------------------------------------- before a decision

def glance(store, s, t):
    """One file as it is now, also while it waits for a review: its errors, and a picture when it is a 3D thing by itself."""
    job = dict(kind='thing', scene='', node='res://'+t['path'][len(root_of(s)):], play='', keys=[], seconds=0, turns=1, across=1)
    result, found, prints, png, _, _ = run_job(store, s, job, 640, 480, 60)
    here = t['path'][len(root_of(s)):]
    own = [e for e in found if e.get('file') == here]
    out = dict(errors=own or found, **({'printed': prints} if prints else {}))
    if png:
        return dict(out, size=result.get('size'), _images=[png], note='The waiting version by itself. '+('' if found else 'Does it look as asked, from the front and in the right size?'))
    return dict(out, note='The waiting version was loaded. '+('It has errors, listed here.' if found else 'It is not a 3D thing by itself, so there is no picture: '+result.get('problem', '')+'. Use hads_godot picture with play to see it in the game: waiting versions are used there too.'))


def seen(s, key, stage):
    """Whether this version was run in any way: a check, or a picture."""
    from . import looks
    return (s.get('godot_check') or {}).get('versions', {}).get(key) == stage or any(p['stages'].get(key) == stage for p in looks.view(s)['pictures'].values())


# ---------------------------------------------------------------- a program of its own

PRESET = '''[preset.0]
name="Formics"
platform="Windows Desktop"
runnable=true
dedicated_server=false
custom_features=""
export_filter="all_resources"
include_filter="*.json,*.txt,*.csv"
exclude_filter="formics_*"
export_path=""

[preset.0.options]
'''
LICENCES = '''extends SceneTree
func _initialize() -> void:
	var f := FileAccess.open("res://../licences.txt", FileAccess.WRITE)
	f.store_string("This game runs on the Godot Engine.\\n\\n" + Engine.get_license_text() + "\\n\\nParts used by the engine:\\n")
	for c in Engine.get_copyright_info():
		f.store_string("\\n" + str(c.name) + "\\n")
		for p in c.parts: f.store_string("  " + ", ".join(PackedStringArray(p.copyright)) + "  (" + str(p.license) + ")\\n")
	var all := Engine.get_license_info()
	for k in all: f.store_string("\\n\\n==== " + str(k) + " ====\\n" + str(all[k]))
	f.close()
	quit()
'''


def program(store, s, folder=None):
    """The finished game as a program that starts without Formics and without Godot. Returns its path.

    The engine itself can start a packed game that lies beside it under the same name, so nothing has to be downloaded. The game is
    packed inside the locked box. Only approved files go in."""
    waiting = [t['path'] for t in s['tasks'].values() if t['status'] not in ('verified', 'cancelled')]
    require(not waiting, 'Not finished yet: '+', '.join(waiting)[:160])
    repo = Path(s['binding']['repo'])
    name = re.sub(r'[^\w .()-]', '', repo.name).strip(' .') or 'game'
    dest = Path(folder) if folder else repo.parent/'Finished games'/name
    with prepared(store, s) as (root, game, exe, used), hidden_desktop() as desktop:
        require(main_scene(game), 'project.godot names no main scene')
        first = load(root, game, exe, desktop)
        (game/'export_presets.cfg').write_text(PRESET, encoding='utf8')
        (game/'formics_licences.gd').write_text(LICENCES, encoding='utf8')
        box(root, exe, ['--headless', '--path', str(game), '--script', 'res://formics_licences.gd'], desktop, 60)
        pack = root/'out'/'game.pck'
        code, text = box(root, exe, ['--headless', '--path', str(game), '--export-pack', 'Formics', pack.as_posix()], desktop, 180)
        found = errors(first+'\n'+text)
        require(pack.is_file() and pack.stat().st_size > 1000, 'Godot could not pack the game'+(': '+found[0]['text'][:160] if found else ''))
        dest.mkdir(parents=True, exist_ok=True)
        try:
            engine_copy = dest/(name+'.exe')
            if not engine_copy.is_file() or digest(engine_copy.read_bytes()) != digest(exe.read_bytes()):
                shutil.copyfile(exe, engine_copy)
            shutil.copyfile(pack, dest/(name+'.pck'))
        except PermissionError:
            raise ValueError('The game is still open. Close it, then try again') from None
        licences = root/'out'/'licences.txt'
        if licences.is_file():
            shutil.copyfile(licences, dest/'licences.txt')
    return dest/(name+'.exe')
