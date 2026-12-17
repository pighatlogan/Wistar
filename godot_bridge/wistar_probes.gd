extends Node

const TRAIL_SAMPLE_TICKS: int = 12
const SNAG_WINDOW_TICKS: int = 33
const SQUEEZE_WINDOW_TICKS: int = 36
const JITTER_WINDOW_TICKS: int = 30
const OCCLUDE_WINDOW_TICKS: int = 15

var _kill_y: float = -25.0
var _expected_walk_speed: float = 6.5
var _findings: Array[Dictionary] = []
var _trail: Array[Array] = []
var _visited_voxels: Dictionary = {}
var _pos_history: Array[Vector3] = []
var _floor_history: Array[bool] = []
var _prev_pos: Vector3 = Vector3.ZERO
var _has_prev_pos: bool = false
var _prev_cam_pos: Vector3 = Vector3.ZERO
var _prev_cam_fwd: Vector3 = Vector3.FORWARD
var _has_prev_cam: bool = false
var _last_safe_pos: Vector3 = Vector3.ZERO
var _has_safe_pos: bool = false
var _in_drop_recovery: bool = false
var _drop_origin_y: float = 0.0
var _drop_recovery_ticks: int = 0
var _occluded_ticks: int = 0
var _squeeze_ticks: int = 0
var _cooldowns: Dictionary = {}
var _finding_seq: int = 0
var _void_triggered: bool = false
var _current_intent: String = "navigate"
var _was_pushing: bool = false
var _push_start_pos: Vector3 = Vector3.ZERO
var _push_dir: Vector3 = Vector3.ZERO


func setup(kill_y: float, expected_walk_speed: float) -> void:
	_kill_y = kill_y
	_expected_walk_speed = maxf(expected_walk_speed, 1.0)


func is_in_drop_recovery() -> bool:
	return _in_drop_recovery


func get_last_safe_pos() -> Vector3:
	return _last_safe_pos


func has_void_triggered() -> bool:
	return _void_triggered


func record_custom_finding(
	severity: String, kind: String, tick: int, pos: Vector3, detail: String, meta: Dictionary = {}
) -> void:
	_add_finding(severity, kind, tick, pos, detail, meta, 0)


func sample_tick(
	tick: int,
	player: CharacterBody3D,
	camera: Camera3D,
	move_world_dir: Vector3,
	jump_or_hop_pressed: bool,
	intent: String = "navigate",
	forward_blocked: bool = false
) -> void:
	if player == null or not is_instance_valid(player):
		return
	_current_intent = intent if not intent.is_empty() else "navigate"
	var pos: Vector3 = player.global_position
	var on_floor: bool = player.is_on_floor()
	var vox: Vector3i = Vector3i(floori(pos.x), floori(pos.y * 0.5), floori(pos.z))
	_visited_voxels[vox] = true

	if tick % TRAIL_SAMPLE_TICKS == 0:
		(
			_trail
			. append(
				[
					snappedf(pos.x, 0.01),
					snappedf(pos.y, 0.01),
					snappedf(pos.z, 0.01),
					on_floor,
				]
			)
		)

	_pos_history.append(pos)
	if _pos_history.size() > 48:
		_pos_history.remove_at(0)

	_floor_history.append(on_floor)
	if _floor_history.size() > JITTER_WINDOW_TICKS:
		_floor_history.remove_at(0)

	if on_floor and not _in_drop_recovery and pos.y >= _kill_y + 1.0:
		_last_safe_pos = pos
		_has_safe_pos = true

	_check_void_and_drop(tick, pos, on_floor)
	if _current_intent == "wall_probe_push":
		_check_wall_clip(tick, pos, on_floor, move_world_dir)
		_squeeze_ticks = 0
	else:
		_was_pushing = false
		_check_collisions_and_snags(tick, player, pos, move_world_dir, forward_blocked)
	_check_stair_jitter(tick, pos, move_world_dir, jump_or_hop_pressed)
	_check_camera(tick, player, camera, pos)

	_prev_pos = pos
	_has_prev_pos = true


func get_findings() -> Array[Dictionary]:
	return _findings


func get_trail() -> Array[Array]:
	return _trail


func get_visited_voxel_count() -> int:
	return _visited_voxels.size()


func _check_wall_clip(tick: int, pos: Vector3, on_floor: bool, move_world_dir: Vector3) -> void:
	var dir_xz: Vector3 = Vector3(move_world_dir.x, 0.0, move_world_dir.z)
	if dir_xz.length_squared() < 0.01:
		return
	if not _was_pushing:
		_was_pushing = true
		_push_start_pos = pos
		_push_dir = dir_xz.normalized()
		return
	var pen: float = (pos - _push_start_pos).dot(_push_dir)
	if on_floor and pen > 0.75:
		_add_finding(
			"hard_fail",
			"wall_clip",
			tick,
			pos,
			"Player pushed %.2fm through wall during wall probe" % pen,
			{"penetration_m": snappedf(pen, 0.01)},
			120
		)
		_push_start_pos = pos


func _check_void_and_drop(tick: int, pos: Vector3, on_floor: bool) -> void:
	if pos.y < _kill_y:
		if not _void_triggered:
			_void_triggered = true
			_add_finding(
				"hard_fail",
				"void_fall",
				tick,
				pos,
				"Player fell below kill_y (%.2f < %.2f)" % [pos.y, _kill_y],
				{"kill_y": _kill_y},
				180
			)
		return
	if _has_prev_pos and (_prev_pos.y - pos.y) > 8.0:
		_add_finding(
			"hard_fail",
			"void_fall",
			tick,
			pos,
			"Sudden downward floor clip of %.2fm in one tick" % (_prev_pos.y - pos.y),
			{"drop": snappedf(_prev_pos.y - pos.y, 0.01)},
			180
		)
	if _has_safe_pos and not _in_drop_recovery:
		if on_floor and (_last_safe_pos.y - pos.y) > 1.6:
			_in_drop_recovery = true
			_drop_origin_y = _last_safe_pos.y
			_drop_recovery_ticks = 0
	elif _in_drop_recovery:
		_drop_recovery_ticks += 1
		if pos.y >= _drop_origin_y - 0.85:
			_in_drop_recovery = false
			_drop_recovery_ticks = 0
		elif _drop_recovery_ticks >= 240:
			_add_finding(
				"hard_fail",
				"softlock",
				tick,
				pos,
				"Unable to escape %.2fm drop pocket within 4.0s" % (_drop_origin_y - pos.y),
				{"drop_origin_y": snappedf(_drop_origin_y, 0.01)},
				240
			)
			_in_drop_recovery = false
			_drop_recovery_ticks = 0


func _check_collisions_and_snags(
	tick: int, player: CharacterBody3D, pos: Vector3, move_world_dir: Vector3, forward_blocked: bool
) -> void:
	var move_xz: Vector3 = Vector3(move_world_dir.x, 0.0, move_world_dir.z)
	if move_xz.length_squared() < 0.25 or _pos_history.size() < SNAG_WINDOW_TICKS:
		_squeeze_ticks = 0
		return
	move_xz = move_xz.normalized()
	var old_pos: Vector3 = _pos_history[_pos_history.size() - SNAG_WINDOW_TICKS]
	var disp_xz: float = Vector2(pos.x - old_pos.x, pos.z - old_pos.z).length()

	var col_count: int = player.get_slide_collision_count()
	var wall_normals: Array[Vector3] = []
	for i: int in range(col_count):
		var col: KinematicCollision3D = player.get_slide_collision(i)
		if col == null:
			continue
		var n: Vector3 = col.get_normal()
		if absf(n.y) > 0.4:
			continue
		var n_xz: Vector3 = Vector3(n.x, 0.0, n.z)
		if n_xz.length_squared() > 0.12:
			wall_normals.append(n_xz.normalized())

	var has_opposing: bool = false
	for a: int in range(wall_normals.size()):
		for b: int in range(a + 1, wall_normals.size()):
			if wall_normals[a].dot(wall_normals[b]) < -0.5:
				has_opposing = true
				break
		if has_opposing:
			break

	if has_opposing and disp_xz < 0.12:
		_add_finding(
			"hard_fail",
			"capsule_pinch",
			tick,
			pos,
			"Player pinched between opposing colliders (disp %.2fm)" % disp_xz,
			{"disp_m": snappedf(disp_xz, 0.01)},
			90
		)
		return

	if disp_xz < 0.08 and not wall_normals.is_empty() and not forward_blocked:
		var best_dot: float = -1.0
		for wn: Vector3 in wall_normals:
			best_dot = maxf(best_dot, wn.dot(move_xz))
		if best_dot > -0.62:
			_add_finding(
				"hard_fail",
				"hard_snag",
				tick,
				pos,
				(
					"Glancing wall/stair snag stalled movement (disp %.2fm, dot %.2f)"
					% [disp_xz, best_dot]
				),
				{"disp_m": snappedf(disp_xz, 0.01), "dot": snappedf(best_dot, 0.01)},
				90
			)
			return

	var win_sec: float = float(SNAG_WINDOW_TICKS) / 60.0
	var speed_xz: float = disp_xz / maxf(win_sec, 0.01)
	var bilateral: bool = has_opposing or _has_bilateral_squeeze_rays(player, pos, move_xz)
	if bilateral and speed_xz > 0.15 and speed_xz < _expected_walk_speed * 0.28:
		_squeeze_ticks += 1
		if _squeeze_ticks >= SQUEEZE_WINDOW_TICKS:
			_add_finding(
				"soft_warn",
				"tight_squeeze",
				tick,
				pos,
				"Bilateral tight squeeze (%.2f m/s vs %.2f m/s)" % [speed_xz, _expected_walk_speed],
				{"speed_mps": snappedf(speed_xz, 0.01)},
				120
			)
			_squeeze_ticks = 0
	else:
		_squeeze_ticks = 0


func _has_bilateral_squeeze_rays(player: CharacterBody3D, pos: Vector3, move_xz: Vector3) -> bool:
	var world_3d: World3D = player.get_world_3d()
	if world_3d == null:
		return false
	var space: PhysicsDirectSpaceState3D = world_3d.direct_space_state
	var origin: Vector3 = pos + Vector3(0.0, 0.9, 0.0)
	var side: Vector3 = Vector3(-move_xz.z, 0.0, move_xz.x).normalized()
	var q_left: PhysicsRayQueryParameters3D = PhysicsRayQueryParameters3D.create(
		origin, origin + side * 0.85
	)
	q_left.exclude = [player.get_rid()]
	var hit_left: Dictionary = space.intersect_ray(q_left)
	if hit_left.is_empty():
		return false
	var q_right: PhysicsRayQueryParameters3D = PhysicsRayQueryParameters3D.create(
		origin, origin - side * 0.85
	)
	q_right.exclude = [player.get_rid()]
	var hit_right: Dictionary = space.intersect_ray(q_right)
	return not hit_right.is_empty()


func _check_stair_jitter(
	tick: int, pos: Vector3, move_world_dir: Vector3, jump_or_hop_pressed: bool
) -> void:
	if jump_or_hop_pressed or move_world_dir.length_squared() < 0.2:
		return
	if _floor_history.size() < JITTER_WINDOW_TICKS:
		return
	var flips: int = 0
	for i: int in range(1, _floor_history.size()):
		if _floor_history[i] != _floor_history[i - 1]:
			flips += 1
	if flips >= 4:
		_add_finding(
			"soft_warn",
			"stair_jitter",
			tick,
			pos,
			"Floor contact flickered %d times in 0.5s while moving" % flips,
			{"flips": flips},
			120
		)


func _check_camera(
	tick: int, player: CharacterBody3D, camera: Camera3D, player_pos: Vector3
) -> void:
	if camera == null or not is_instance_valid(camera):
		return
	var cam_pos: Vector3 = camera.global_position
	var cam_fwd: Vector3 = -camera.global_transform.basis.z.normalized()
	if _has_prev_cam:
		var delta_pos: float = cam_pos.distance_to(_prev_cam_pos)
		var angle_deg: float = rad_to_deg(_prev_cam_fwd.angle_to(cam_fwd))
		if delta_pos > 1.2 or angle_deg > 45.0:
			_add_finding(
				"soft_warn",
				"camera_snap",
				tick,
				player_pos,
				"Camera snapped %.2fm / %.1f deg in one tick" % [delta_pos, angle_deg],
				{"delta_m": snappedf(delta_pos, 0.01), "angle_deg": snappedf(angle_deg, 0.1)},
				90
			)
	_prev_cam_pos = cam_pos
	_prev_cam_fwd = cam_fwd
	_has_prev_cam = true

	var world_3d: World3D = player.get_world_3d()
	if world_3d == null:
		return
	var space: PhysicsDirectSpaceState3D = world_3d.direct_space_state
	var target: Vector3 = player_pos + Vector3(0.0, 1.35, 0.0)
	var query: PhysicsRayQueryParameters3D = PhysicsRayQueryParameters3D.create(cam_pos, target)
	query.exclude = [player.get_rid()]
	var hit: Dictionary = space.intersect_ray(query)
	if not hit.is_empty():
		var hit_pos: Vector3 = _as_v3(hit.get("position", target), target)
		if hit_pos.distance_to(target) > 0.45:
			_occluded_ticks += 1
			if _occluded_ticks >= OCCLUDE_WINDOW_TICKS:
				_add_finding(
					"soft_warn",
					"camera_occlusion",
					tick,
					player_pos,
					"Camera line-of-sight occluded for >0.25s",
					{},
					150
				)
				_occluded_ticks = 0
			return
	_occluded_ticks = 0


func _add_finding(
	severity: String,
	kind: String,
	tick: int,
	pos: Vector3,
	detail: String,
	meta: Dictionary,
	cooldown_ticks: int
) -> void:
	var last_tick: int = _as_int(_cooldowns.get(kind, -9999), -9999)
	if cooldown_ticks > 0 and (tick - last_tick) < cooldown_ticks:
		return
	_cooldowns[kind] = tick
	_finding_seq += 1
	var enriched_meta: Dictionary = meta.duplicate()
	enriched_meta["intent"] = _current_intent
	(
		_findings
		. append(
			{
				"id": "F-%03d" % _finding_seq,
				"severity": severity,
				"kind": kind,
				"intent": _current_intent,
				"tick": tick,
				"pos": [snappedf(pos.x, 0.01), snappedf(pos.y, 0.01), snappedf(pos.z, 0.01)],
				"detail": detail,
				"meta": enriched_meta,
			}
		)
	)


func _as_int(v: Variant, fb: int = 0) -> int:
	if v is int:
		var i: int = v
		return i
	if v is float:
		var f: float = v
		return int(f)
	return fb


func _as_v3(v: Variant, fb: Vector3 = Vector3.ZERO) -> Vector3:
	if v is Vector3:
		var r: Vector3 = v
		return r
	return fb
