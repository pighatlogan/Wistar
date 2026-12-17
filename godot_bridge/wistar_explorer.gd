extends Node

const GRID_STEP: float = 2.0
const REACH_DIST_SQ: float = 2.5
const WHISKER_REACH: float = 2.2
const WHISKER_BLOCK_DIST: float = 1.1
const WALL_PUSH_TICKS: int = 22
const WALL_SCRAPE_TICKS: int = 50

var _origin: Vector3 = Vector3.ZERO
var _radius: float = 30.0
var _visited: Dictionary = {}
var _candidates: Dictionary = {}
var _blocked: Dictionary = {}
var _probed_walls: Dictionary = {}
var _target_cell: Vector3i = Vector3i.ZERO
var _has_target: bool = false
var _target_ticks: int = 0
var _rng: RandomNumberGenerator = RandomNumberGenerator.new()
var _wall_probe_phase: int = 0
var _wall_probe_ticks: int = 0
var _probe_normal: Vector3 = Vector3.FORWARD
var _probe_sign: float = 1.0
var _airlock_enabled: bool = false
var _airlock_entry: Vector3 = Vector3.ZERO
var _airlock_phase: int = 0
var _airlock_phase_ticks: int = 0
var _airlock_frames: Array[Vector3] = []
var _airlock_frame_idx: int = 0
var _airlock_thrash_left: int = 0
var _airlock_saw_preload: bool = false
var _airlock_saw_commit: bool = false
var _airlock_saw_deep: bool = false
var _airlock_reported_fail: bool = false


func setup(origin: Vector3, radius: float, seed_val: int, airlock_cfg: Dictionary) -> void:
	_origin = origin
	_radius = maxf(radius, 6.0)
	_rng.seed = seed_val
	_airlock_enabled = _as_bool(airlock_cfg.get("airlock_test", false), false)
	var entry_arr: Array = _as_arr(airlock_cfg.get("airlock_entry", []))
	if entry_arr.size() >= 3:
		_airlock_entry = Vector3(
			_as_float(entry_arr[0]), _as_float(entry_arr[1]), _as_float(entry_arr[2])
		)
	else:
		_airlock_entry = origin
	_seed_neighbors(_to_cell(origin))


func bind_world_airlock(world: Node) -> void:
	if not _airlock_enabled or world == null:
		return
	if not world.has_method(&"get_airlock_passage"):
		return
	var airlock_var: Variant = world.call(&"get_airlock_passage")
	if not (airlock_var is Node3D):
		return
	var airlock: Node3D = airlock_var
	var _c0: Error = airlock.connect(&"preload_triggered", _on_airlock_preload)
	var _c1: Error = airlock.connect(&"commit_triggered", _on_airlock_commit)
	var _c2: Error = airlock.connect(&"deep_seal_triggered", _on_airlock_deep_seal)
	if (
		airlock.has_method(&"get_top_entry_transform")
		and airlock.has_method(&"get_bottom_socket_transform")
	):
		var top_xf: Transform3D = _as_xf(airlock.call(&"get_top_entry_transform"))
		var bot_xf: Transform3D = _as_xf(airlock.call(&"get_bottom_socket_transform"))
		var mid_pos: Vector3 = top_xf.origin.lerp(bot_xf.origin, 0.5)
		var deep_pos: Vector3 = bot_xf.origin - bot_xf.basis.z * 3.0
		_airlock_frames = [_airlock_entry, top_xf.origin, mid_pos, bot_xf.origin, deep_pos]
		_airlock_phase = 1
	else:
		_airlock_enabled = false


func compute_controls(
	tick: int, player: CharacterBody3D, camera: Camera3D, probes: Node, world: Node
) -> Dictionary:
	var pos: Vector3 = player.global_position
	var cur_cell: Vector3i = _to_cell(pos)
	_visited[cur_cell] = true
	var _rem_cand: bool = _candidates.erase(cur_cell)
	_seed_neighbors(cur_cell)

	var desired_dir: Vector3 = Vector3.ZERO
	var sprint_on: bool = false
	var jump_on: bool = false
	var hop_on: bool = false
	var intent: String = "navigate"
	var forward_blocked: bool = false

	if _as_bool(probes.call(&"is_in_drop_recovery"), false):
		intent = "drop_recovery"
		var safe_pos: Vector3 = _as_v3(probes.call(&"get_last_safe_pos"))
		var safe_dir: Vector3 = safe_pos - pos
		safe_dir.y = 0.0
		var raw_dir: Vector3 = (
			safe_dir.normalized() if safe_dir.length_squared() > 0.01 else Vector3.FORWARD
		)
		var steered: Dictionary = _steer_with_whiskers(player, raw_dir)
		desired_dir = _as_v3(steered.get("dir", raw_dir), raw_dir)
		forward_blocked = _as_bool(steered.get("forward_blocked", false), false)
		sprint_on = true
		jump_on = (tick % 18) == 0
		hop_on = (tick % 25) == 10
	elif _airlock_enabled and _airlock_phase > 0 and _airlock_phase <= 3:
		var air_res: Dictionary = _step_airlock_torture(tick, player, pos, probes, world)
		var raw_air: Vector3 = _as_v3(air_res.get("dir", Vector3.ZERO))
		var steered_air: Dictionary = _steer_with_whiskers(player, raw_air)
		desired_dir = _as_v3(steered_air.get("dir", raw_air), raw_air)
		forward_blocked = _as_bool(steered_air.get("forward_blocked", false), false)
		intent = str(air_res.get("intent", "airlock_rush"))
		sprint_on = _as_bool(air_res.get("sprint", false), false)
		hop_on = _as_bool(air_res.get("hop", false), false)
	else:
		var nav_res: Dictionary = _step_frontier_and_probe(tick, player, pos, cur_cell)
		desired_dir = _as_v3(nav_res.get("dir", Vector3.ZERO))
		intent = str(nav_res.get("intent", "navigate"))
		forward_blocked = _as_bool(nav_res.get("forward_blocked", false), false)
		if intent == "navigate":
			sprint_on = (tick % 240) > 130
			hop_on = (tick % 150) == 45
			jump_on = (tick % 210) == 90

	var move_vec: Vector2 = _world_dir_to_input(desired_dir, player, camera)
	var yaw_axis: float = _compute_camera_yaw(desired_dir, camera)
	return {
		"move_vec": move_vec,
		"world_dir": desired_dir,
		"yaw_axis": yaw_axis,
		"sprint": sprint_on,
		"jump": jump_on,
		"hop": hop_on,
		"intent": intent,
		"forward_blocked": forward_blocked,
	}


func _step_frontier_and_probe(
	_tick: int, player: CharacterBody3D, pos: Vector3, cur_cell: Vector3i
) -> Dictionary:
	if _wall_probe_phase == 1:
		_wall_probe_ticks -= 1
		if _wall_probe_ticks <= 0:
			_wall_probe_phase = 2
			_wall_probe_ticks = WALL_SCRAPE_TICKS
		return {
			"dir": (-_probe_normal).normalized(),
			"intent": "wall_probe_push",
			"forward_blocked": true,
		}

	if _wall_probe_phase == 2:
		_wall_probe_ticks -= 1
		var tangent: Vector3 = Vector3(-_probe_normal.z, 0.0, _probe_normal.x) * _probe_sign
		if _is_dir_blocked(player, tangent, 0.95) or _wall_probe_ticks <= 0:
			_wall_probe_phase = 0
		else:
			var scrape_dir: Vector3 = (tangent - _probe_normal * 0.15).normalized()
			return {
				"dir": scrape_dir,
				"intent": "wall_probe_scrape",
				"forward_blocked": _is_dir_blocked(player, scrape_dir, 0.9),
			}

	var new_wall: Vector3 = _find_unprobed_wall_normal(player, pos)
	if new_wall.length_squared() > 0.1:
		_probe_normal = new_wall.normalized()
		_probe_sign = 1.0 if _rng.randf() < 0.5 else -1.0
		_wall_probe_phase = 1
		_wall_probe_ticks = WALL_PUSH_TICKS
		return {
			"dir": (-_probe_normal).normalized(),
			"intent": "wall_probe_push",
			"forward_blocked": true,
		}

	var target_world: Vector3 = _cell_to_world(_target_cell)
	var dist_xz: float = Vector2(target_world.x - pos.x, target_world.z - pos.z).length_squared()
	_target_ticks += 1
	if not _has_target or dist_xz < REACH_DIST_SQ or _target_ticks > 160:
		if _has_target and dist_xz >= REACH_DIST_SQ and _target_ticks > 160:
			_blocked[_target_cell] = true
			var _rem: bool = _candidates.erase(_target_cell)
		_pick_next_target(cur_cell)
		target_world = _cell_to_world(_target_cell)

	var dir: Vector3 = target_world - pos
	dir.y = 0.0
	if dir.length_squared() < 0.01:
		var ang: float = _rng.randf() * TAU
		dir = Vector3(cos(ang), 0.0, sin(ang))
	else:
		dir = dir.normalized()

	var steered: Dictionary = _steer_with_whiskers(player, dir)
	return {
		"dir": _as_v3(steered.get("dir", dir), dir),
		"intent": "navigate",
		"forward_blocked": _as_bool(steered.get("forward_blocked", false), false),
	}


func _find_unprobed_wall_normal(player: CharacterBody3D, pos: Vector3) -> Vector3:
	for i: int in range(player.get_slide_collision_count()):
		var col: KinematicCollision3D = player.get_slide_collision(i)
		if col == null:
			continue
		var n: Vector3 = col.get_normal()
		if absf(n.y) > 0.35:
			continue
		var n_xz: Vector3 = Vector3(n.x, 0.0, n.z)
		if n_xz.length_squared() < 0.15:
			continue
		n_xz = n_xz.normalized()
		var wall_key: String = (
			"%d_%d_%d_%d"
			% [
				roundi(pos.x * 0.5),
				roundi(pos.z * 0.5),
				roundi(n_xz.x * 2.0),
				roundi(n_xz.z * 2.0),
			]
		)
		if not _probed_walls.has(wall_key):
			_probed_walls[wall_key] = true
			return n_xz
	return Vector3.ZERO


func _steer_with_whiskers(player: CharacterBody3D, desired_dir: Vector3) -> Dictionary:
	if desired_dir.length_squared() < 0.01:
		return {"dir": Vector3.ZERO, "forward_blocked": false}
	var base_dir: Vector3 = Vector3(desired_dir.x, 0.0, desired_dir.z).normalized()
	var center_dist: float = _ray_clearance(player, base_dir, WHISKER_REACH)
	if center_dist >= WHISKER_REACH * 0.92:
		return {"dir": base_dir, "forward_blocked": false}

	var best_dir: Vector3 = base_dir
	var best_score: float = center_dist
	var angles: Array[float] = [28.0, -28.0, 58.0, -58.0, 88.0, -88.0]
	for deg: float in angles:
		var cand: Vector3 = base_dir.rotated(Vector3.UP, deg_to_rad(deg)).normalized()
		var clear_d: float = _ray_clearance(player, cand, WHISKER_REACH)
		var score: float = clear_d - absf(deg) * 0.005
		if score > best_score:
			best_score = score
			best_dir = cand
	return {
		"dir": best_dir,
		"forward_blocked":
		_ray_clearance(player, best_dir, WHISKER_BLOCK_DIST) < WHISKER_BLOCK_DIST,
	}


func _is_dir_blocked(player: CharacterBody3D, dir: Vector3, reach: float) -> bool:
	return _ray_clearance(player, dir, reach) < reach


func _ray_clearance(player: CharacterBody3D, dir: Vector3, reach: float) -> float:
	var world_3d: World3D = player.get_world_3d()
	if world_3d == null or dir.length_squared() < 0.001:
		return reach
	var space: PhysicsDirectSpaceState3D = world_3d.direct_space_state
	var origin: Vector3 = player.global_position + Vector3(0.0, 0.9, 0.0)
	var end_pt: Vector3 = origin + dir.normalized() * reach
	var query: PhysicsRayQueryParameters3D = PhysicsRayQueryParameters3D.create(origin, end_pt)
	query.exclude = [player.get_rid()]
	var hit: Dictionary = space.intersect_ray(query)
	if hit.is_empty():
		return reach
	var hit_pos: Vector3 = _as_v3(hit.get("position", end_pt), end_pt)
	return origin.distance_to(hit_pos)


func _step_airlock_torture(
	tick: int, _player: CharacterBody3D, pos: Vector3, probes: Node, world: Node
) -> Dictionary:
	_airlock_phase_ticks += 1
	if _airlock_frames.is_empty():
		_airlock_phase = 4
		return {"dir": Vector3.ZERO, "sprint": false, "hop": false, "intent": "airlock_rush"}

	var target: Vector3 = _airlock_frames[clampi(_airlock_frame_idx, 0, _airlock_frames.size() - 1)]
	var to_target: Vector3 = target - pos
	to_target.y = 0.0
	var dist: float = to_target.length()
	var intent_name: String = "airlock_thrash" if _airlock_phase == 2 else "airlock_rush"

	if _airlock_phase == 1:
		if dist < 1.35:
			_airlock_frame_idx += 1
			if _airlock_frame_idx >= _airlock_frames.size():
				_verify_airlock_entry_state(tick, pos, probes, world)
				_airlock_phase = 2
				_airlock_thrash_left = 4
				_airlock_frame_idx = 2
				_airlock_phase_ticks = 0
		elif _airlock_phase_ticks > 900:
			_report_airlock_fail(tick, pos, probes, "Timed out traversing airlock sprint rush")
			_airlock_phase = 4
	elif _airlock_phase == 2:
		if dist < 1.4:
			if _airlock_thrash_left > 0:
				_airlock_thrash_left -= 1
				_airlock_frame_idx = 1 if _airlock_frame_idx >= 2 else 3
			else:
				_airlock_phase = 3
				_airlock_frame_idx = 0
		elif _airlock_phase_ticks > 720:
			_airlock_phase = 3
			_airlock_frame_idx = 0
	elif _airlock_phase == 3:
		if dist < 1.6:
			_verify_airlock_exit_state(tick, pos, probes, world)
			_airlock_phase = 4
		elif _airlock_phase_ticks > 1200:
			_airlock_phase = 4

	var dir: Vector3 = to_target.normalized() if dist > 0.05 else Vector3.ZERO
	return {
		"dir": dir,
		"sprint": _airlock_phase == 1,
		"hop": _airlock_phase == 1 and (tick % 45) == 0,
		"intent": intent_name,
	}


func _verify_airlock_entry_state(tick: int, pos: Vector3, probes: Node, world: Node) -> void:
	if not _airlock_saw_preload or not _airlock_saw_commit or not _airlock_saw_deep:
		_report_airlock_fail(
			tick,
			pos,
			probes,
			(
				"Airlock sprint missed triggers (preload=%s commit=%s deep=%s)"
				% [str(_airlock_saw_preload), str(_airlock_saw_commit), str(_airlock_saw_deep)]
			)
		)
	if world != null and world.has_method(&"is_surface_detached"):
		var detached: bool = _as_bool(world.call(&"is_surface_detached"), false)
		if not detached:
			_report_airlock_fail(tick, pos, probes, "Surface did not detach after DeepSealZone")


func _verify_airlock_exit_state(tick: int, pos: Vector3, probes: Node, world: Node) -> void:
	if world != null and world.has_method(&"is_surface_detached"):
		var detached: bool = _as_bool(world.call(&"is_surface_detached"), false)
		if detached:
			_report_airlock_fail(tick, pos, probes, "Surface remained detached after airlock exit")


func _report_airlock_fail(tick: int, pos: Vector3, probes: Node, msg: String) -> void:
	if _airlock_reported_fail:
		return
	_airlock_reported_fail = true
	var _r: Variant = probes.call(
		&"record_custom_finding", "hard_fail", "airlock_failure", tick, pos, msg, {}
	)


func _on_airlock_preload() -> void:
	_airlock_saw_preload = true


func _on_airlock_commit() -> void:
	_airlock_saw_commit = true


func _on_airlock_deep_seal(inside: bool) -> void:
	if inside:
		_airlock_saw_deep = true


func _seed_neighbors(cell: Vector3i) -> void:
	for dx: int in range(-1, 2):
		for dz: int in range(-1, 2):
			if dx == 0 and dz == 0:
				continue
			var nb: Vector3i = Vector3i(cell.x + dx, cell.y, cell.z + dz)
			if _visited.has(nb) or _blocked.has(nb):
				continue
			var w: Vector3 = _cell_to_world(nb)
			if Vector2(w.x - _origin.x, w.z - _origin.z).length() <= _radius:
				_candidates[nb] = true


func _pick_next_target(cur_cell: Vector3i) -> void:
	var best_cell: Vector3i = cur_cell
	var best_score: float = INF
	for cand_var: Variant in _candidates.keys():
		var cand: Vector3i = _as_v3i(cand_var)
		var d: float = Vector2(float(cand.x - cur_cell.x), float(cand.z - cur_cell.z)).length()
		var jitter: float = _rng.randf() * 0.6
		if d + jitter < best_score:
			best_score = d + jitter
			best_cell = cand
	if best_score == INF:
		var ang: float = _rng.randf() * TAU
		var r: float = _rng.randf_range(4.0, _radius * 0.75)
		best_cell = _to_cell(_origin + Vector3(cos(ang) * r, 0.0, sin(ang) * r))
	_target_cell = best_cell
	_has_target = true
	_target_ticks = 0


func _to_cell(pos: Vector3) -> Vector3i:
	return Vector3i(roundi(pos.x / GRID_STEP), 0, roundi(pos.z / GRID_STEP))


func _cell_to_world(cell: Vector3i) -> Vector3:
	return Vector3(float(cell.x) * GRID_STEP, _origin.y, float(cell.z) * GRID_STEP)


func _world_dir_to_input(
	desired_dir: Vector3, player: CharacterBody3D, camera: Camera3D
) -> Vector2:
	if desired_dir.length_squared() < 0.01:
		return Vector2.ZERO
	var ref_basis: Basis = (
		camera.global_transform.basis
		if camera != null and is_instance_valid(camera)
		else player.global_transform.basis
	)
	var cam_x: Vector3 = Vector3(ref_basis.x.x, 0.0, ref_basis.x.z)
	var cam_z: Vector3 = Vector3(ref_basis.z.x, 0.0, ref_basis.z.z)
	if cam_x.length_squared() < 0.001 or cam_z.length_squared() < 0.001:
		return Vector2(desired_dir.x, desired_dir.z)
	cam_x = cam_x.normalized()
	cam_z = cam_z.normalized()
	var ix: float = desired_dir.dot(cam_x)
	var iy: float = desired_dir.dot(cam_z)
	var v: Vector2 = Vector2(ix, iy)
	return v.normalized() if v.length() > 1.0 else v


func _compute_camera_yaw(desired_dir: Vector3, camera: Camera3D) -> float:
	if desired_dir.length_squared() < 0.01 or camera == null or not is_instance_valid(camera):
		return 0.0
	var cam_fwd: Vector3 = Vector3(
		-camera.global_transform.basis.z.x, 0.0, -camera.global_transform.basis.z.z
	)
	if cam_fwd.length_squared() < 0.001:
		return 0.0
	cam_fwd = cam_fwd.normalized()
	var cross_y: float = cam_fwd.cross(desired_dir).y
	return clampf(-cross_y * 0.9, -0.65, 0.65)


func _as_float(v: Variant, fb: float = 0.0) -> float:
	if v is float:
		var f: float = v
		return f
	if v is int:
		var i: int = v
		return float(i)
	return fb


func _as_bool(v: Variant, fb: bool = false) -> bool:
	if v is bool:
		var b: bool = v
		return b
	return fb


func _as_arr(v: Variant) -> Array:
	if v is Array:
		var a: Array = v
		return a
	return []


func _as_v3(v: Variant, fb: Vector3 = Vector3.ZERO) -> Vector3:
	if v is Vector3:
		var r: Vector3 = v
		return r
	return fb


func _as_v3i(v: Variant) -> Vector3i:
	if v is Vector3i:
		var r: Vector3i = v
		return r
	return Vector3i.ZERO


func _as_xf(v: Variant) -> Transform3D:
	if v is Transform3D:
		var r: Transform3D = v
		return r
	return Transform3D.IDENTITY
