extends Node

var _config: Dictionary = {}
var _out_dir: String = ""
var _mode: String = "patrol"
var _world: Node = null
var _player: CharacterBody3D = null
var _camera: Camera3D = null
var _tick: int = 0
var _max_ticks: int = 600
var _ready_to_step: bool = false
var _finishing: bool = false
var _capture_stride: int = 5
var _captured_frames: int = 0
var _frames_dir: String = ""

@onready var _driver: Node = $InputDriver
@onready var _probes: Node = $Probes
@onready var _explorer: Node = $Explorer


func _ready() -> void:
	call_deferred(&"_boot")


func _physics_process(_delta: float) -> void:
	if not _ready_to_step or _finishing:
		return
	if _player == null or not is_instance_valid(_player):
		_finish_patrol()
		return
	if _mode == "replay":
		_step_replay_tick()
		return
	_step_patrol_tick()


func _boot() -> void:
	var cfg_path: String = _get_arg("--config")
	_out_dir = _get_arg("--out")
	if cfg_path.is_empty() or _out_dir.is_empty():
		push_error("WistarHarness requires --config=<path> and --out=<dir>")
		get_tree().quit(2)
		return
	_config = _read_json(cfg_path)
	if _config.is_empty():
		push_error("WistarHarness failed to load config: " + cfg_path)
		get_tree().quit(2)
		return

	_mode = str(_config.get("runner_mode", "patrol"))
	var scene_path: String = str(_config.get("scene_path", ""))
	var loaded_res: Variant = ResourceLoader.load(scene_path)
	if not (loaded_res is PackedScene):
		push_error("WistarHarness failed to load scene: " + scene_path)
		get_tree().quit(2)
		return
	var packed: PackedScene = loaded_res
	_world = packed.instantiate()
	if _world == null:
		push_error("WistarHarness failed to instantiate scene: " + scene_path)
		get_tree().quit(2)
		return
	add_child(_world)

	await get_tree().process_frame
	await get_tree().physics_frame
	await get_tree().physics_frame

	var player_group: StringName = StringName(str(_config.get("player_group", "player")))
	var found_player: Node = get_tree().get_first_node_in_group(player_group)
	if not (found_player is CharacterBody3D):
		push_error("WistarHarness could not find player in group: " + str(player_group))
		get_tree().quit(2)
		return
	_player = found_player
	_camera = get_viewport().get_camera_3d()

	var actions: Dictionary = _as_dict(_config.get("actions", {}))
	var _cfg_res: Variant = _driver.call(&"configure", actions, _mode == "patrol")

	if _mode == "replay":
		await _setup_replay()
	else:
		await _setup_patrol()

	_ready_to_step = true


func _setup_patrol() -> void:
	var spawn_arr: Array = _as_arr(_config.get("spawn", []))
	if spawn_arr.size() >= 3:
		_player.global_position = Vector3(
			_as_float(spawn_arr[0]), _as_float(spawn_arr[1]), _as_float(spawn_arr[2])
		)
		_player.velocity = Vector3.ZERO
		_sync_world_chunks()
		await get_tree().physics_frame

	var kill_y: float = _as_float(_config.get("kill_y", -25.0), -25.0)
	var walk_speed: float = _as_float(_config.get("expected_walk_speed", 6.5), 6.5)
	var _pr_res: Variant = _probes.call(&"setup", kill_y, walk_speed)

	var radius: float = _as_float(_config.get("radius", 30.0), 30.0)
	var seed_val: int = _as_int(_config.get("seed", 1337), 1337)
	var _ex_res: Variant = _explorer.call(
		&"setup", _player.global_position, radius, seed_val, _config
	)
	var _ba_res: Variant = _explorer.call(&"bind_world_airlock", _world)

	var duration_sec: float = _as_float(_config.get("duration_sec", 15.0), 15.0)
	_max_ticks = maxi(60, roundi(duration_sec * 60.0))
	Engine.time_scale = 1.0


func _setup_replay() -> void:
	Engine.time_scale = 1.0
	if DisplayServer.get_name() != "headless":
		Input.mouse_mode = Input.MOUSE_MODE_VISIBLE
		DisplayServer.window_set_flag(DisplayServer.WINDOW_FLAG_NO_FOCUS, true)
		DisplayServer.window_set_flag(DisplayServer.WINDOW_FLAG_MOUSE_PASSTHROUGH, true)
	var start_pos: Array = _as_arr(_config.get("start_pos", []))
	if start_pos.size() >= 3:
		_player.global_position = Vector3(
			_as_float(start_pos[0]), _as_float(start_pos[1]), _as_float(start_pos[2])
		)
		_player.velocity = Vector3.ZERO
		_sync_world_chunks()
		await get_tree().physics_frame
	var frames: Array = _as_arr(_config.get("replay_frames", []))
	var _ld_res: Variant = _driver.call(&"load_replay", frames)
	_capture_stride = maxi(1, _as_int(_config.get("capture_stride", 5), 5))
	_frames_dir = _out_dir.path_join("frames")
	var _mk: Error = DirAccess.make_dir_recursive_absolute(_frames_dir)


func _step_patrol_tick() -> void:
	var void_hit: bool = _as_bool(_probes.call(&"has_void_triggered"), false)
	if _tick >= _max_ticks or void_hit:
		_finish_patrol()
		return
	var ctrl: Dictionary = _as_dict(
		_explorer.call(&"compute_controls", _tick, _player, _camera, _probes, _world)
	)
	var move_vec: Vector2 = _as_v2(ctrl.get("move_vec", Vector2.ZERO))
	var world_dir: Vector3 = _as_v3(ctrl.get("world_dir", Vector3.ZERO))
	var yaw_axis: float = _as_float(ctrl.get("yaw_axis", 0.0), 0.0)
	var sprint_on: bool = _as_bool(ctrl.get("sprint", false), false)
	var jump_on: bool = _as_bool(ctrl.get("jump", false), false)
	var hop_on: bool = _as_bool(ctrl.get("hop", false), false)
	var intent: String = str(ctrl.get("intent", "navigate"))
	var forward_blocked: bool = _as_bool(ctrl.get("forward_blocked", false), false)

	var _ap_res: Variant = _driver.call(
		&"apply_controls", _tick, move_vec, yaw_axis, sprint_on, jump_on, hop_on
	)
	var _sp_res: Variant = _probes.call(
		&"sample_tick",
		_tick,
		_player,
		_camera,
		world_dir,
		jump_on or hop_on,
		intent,
		forward_blocked
	)
	_tick += 1


func _step_replay_tick() -> void:
	if not _as_bool(_driver.call(&"has_replay_frames"), false):
		_finish_replay()
		return
	var _frame: Variant = _driver.call(&"step_replay", _tick)
	if (_tick % _capture_stride) == 0:
		call_deferred(&"_capture_viewport_frame", _captured_frames)
		_captured_frames += 1
	_tick += 1


func _capture_viewport_frame(idx: int) -> void:
	if _finishing:
		return
	await RenderingServer.frame_post_draw
	var tex: ViewportTexture = get_viewport().get_texture()
	if tex == null:
		return
	var img: Image = tex.get_image()
	if img == null or img.is_empty():
		return
	var out_path: String = _frames_dir.path_join("frame_%04d.png" % idx)
	var _err: Error = img.save_png(out_path)


func _finish_patrol() -> void:
	if _finishing:
		return
	_finishing = true
	var _rel: Variant = _driver.call(&"release_all")
	Engine.time_scale = 1.0
	var _mk: Error = DirAccess.make_dir_recursive_absolute(_out_dir)

	var raw_result: Dictionary = {
		"scene_path": str(_config.get("scene_path", "")),
		"mode": str(_config.get("trial_mode", "quick")),
		"zone": str(_config.get("zone", "default")),
		"ticks_simulated": _tick,
		"simulated_sec": snappedf(float(_tick) / 60.0, 0.01),
		"visited_voxels": _as_int(_probes.call(&"get_visited_voxel_count"), 0),
		"trail": _as_arr(_probes.call(&"get_trail")),
		"findings": _as_arr(_probes.call(&"get_findings")),
		"seed": _as_int(_config.get("seed", 1337), 1337),
	}
	_write_json(_out_dir.path_join("raw_report.json"), raw_result)
	_write_json(
		_out_dir.path_join("replay.json"),
		{
			"scene_path": str(_config.get("scene_path", "")),
			"seed": _as_int(_config.get("seed", 1337), 1337),
			"trail": _as_arr(_probes.call(&"get_trail")),
			"frames": _as_arr(_driver.call(&"get_records")),
		}
	)
	get_tree().quit(0)


func _finish_replay() -> void:
	if _finishing:
		return
	_finishing = true
	var _rel: Variant = _driver.call(&"release_all")
	call_deferred(&"_flush_and_quit_replay")


func _flush_and_quit_replay() -> void:
	await get_tree().process_frame
	await RenderingServer.frame_post_draw
	get_tree().quit(0)


func _sync_world_chunks() -> void:
	if _world == null or _player == null:
		return
	if _world.has_method(&"get_chunk_streamer"):
		var cs_var: Variant = _world.call(&"get_chunk_streamer")
		if cs_var is Node:
			var cs: Node = cs_var
			var _ok: Variant = cs.call(&"update_focus_position", _player.global_position, true)


func _get_arg(prefix: String) -> String:
	var eq_prefix: String = prefix + "="
	for arg: String in OS.get_cmdline_user_args():
		if arg.begins_with(eq_prefix):
			return arg.substr(eq_prefix.length())
	return ""


func _read_json(path: String) -> Dictionary:
	var txt: String = FileAccess.get_file_as_string(path)
	if txt.is_empty():
		return {}
	var parsed: Variant = JSON.parse_string(txt)
	return _as_dict(parsed)


func _write_json(path: String, payload: Dictionary) -> void:
	var f: FileAccess = FileAccess.open(path, FileAccess.WRITE)
	if f == null:
		return
	var _ok: bool = f.store_string(JSON.stringify(payload, "  "))
	f.close()


func _as_float(v: Variant, fb: float = 0.0) -> float:
	if v is float:
		var f: float = v
		return f
	if v is int:
		var i: int = v
		return float(i)
	return fb


func _as_int(v: Variant, fb: int = 0) -> int:
	if v is int:
		var i: int = v
		return i
	if v is float:
		var f: float = v
		return int(f)
	return fb


func _as_bool(v: Variant, fb: bool = false) -> bool:
	if v is bool:
		var b: bool = v
		return b
	return fb


func _as_dict(v: Variant) -> Dictionary:
	if v is Dictionary:
		var d: Dictionary = v
		return d
	return {}


func _as_arr(v: Variant) -> Array:
	if v is Array:
		var a: Array = v
		return a
	return []


func _as_v2(v: Variant, fb: Vector2 = Vector2.ZERO) -> Vector2:
	if v is Vector2:
		var r: Vector2 = v
		return r
	return fb


func _as_v3(v: Variant, fb: Vector3 = Vector3.ZERO) -> Vector3:
	if v is Vector3:
		var r: Vector3 = v
		return r
	return fb
