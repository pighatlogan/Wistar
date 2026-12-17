extends Node

var _actions: Dictionary = {
	"move_forward": "move_forward",
	"move_back": "move_back",
	"move_left": "move_left",
	"move_right": "move_right",
	"sprint": "sprint",
	"jump": "jump",
	"hop": "hop",
	"camera_left": "camera_left",
	"camera_right": "camera_right",
}
var _held_strengths: Dictionary = {}
var _records: Array[Dictionary] = []
var _replay_frames: Array[Dictionary] = []
var _replay_cursor: int = 0
var _recording_enabled: bool = true


func configure(action_map: Dictionary, recording_enabled: bool) -> void:
	_recording_enabled = recording_enabled
	for key: Variant in action_map.keys():
		var k: String = str(key)
		var v: String = str(action_map[key])
		if not v.is_empty():
			_actions[k] = v


func load_replay(frames: Array) -> void:
	_replay_frames.clear()
	_replay_cursor = 0
	for item: Variant in frames:
		if item is Dictionary:
			var d: Dictionary = item
			_replay_frames.append(d)


func has_replay_frames() -> bool:
	return _replay_cursor < _replay_frames.size()


func step_replay(tick: int) -> Dictionary:
	var frame: Dictionary = {
		"tick": tick,
		"move": [0.0, 0.0],
		"yaw": 0.0,
		"sprint": false,
		"jump": false,
		"hop": false,
	}
	if _replay_cursor < _replay_frames.size():
		frame = _replay_frames[_replay_cursor]
		_replay_cursor += 1
	var move_arr: Array = _as_arr(frame.get("move", [0.0, 0.0]))
	var mx: float = _as_float(move_arr[0], 0.0) if move_arr.size() >= 1 else 0.0
	var my: float = _as_float(move_arr[1], 0.0) if move_arr.size() >= 2 else 0.0
	var yaw: float = _as_float(frame.get("yaw", 0.0), 0.0)
	var sprint_on: bool = _as_bool(frame.get("sprint", false), false)
	var jump_on: bool = _as_bool(frame.get("jump", false), false)
	var hop_on: bool = _as_bool(frame.get("hop", false), false)
	apply_controls(tick, Vector2(mx, my), yaw, sprint_on, jump_on, hop_on)
	return frame


func apply_controls(
	tick: int, move_vec: Vector2, yaw_axis: float, sprint_on: bool, jump_on: bool, hop_on: bool
) -> void:
	var clamped_x: float = clampf(move_vec.x, -1.0, 1.0)
	var clamped_y: float = clampf(move_vec.y, -1.0, 1.0)
	_set_action_strength(_act("move_left"), maxf(0.0, -clamped_x))
	_set_action_strength(_act("move_right"), maxf(0.0, clamped_x))
	_set_action_strength(_act("move_forward"), maxf(0.0, -clamped_y))
	_set_action_strength(_act("move_back"), maxf(0.0, clamped_y))
	var clamped_yaw: float = clampf(yaw_axis, -1.0, 1.0)
	_set_action_strength(_act("camera_left"), maxf(0.0, -clamped_yaw))
	_set_action_strength(_act("camera_right"), maxf(0.0, clamped_yaw))
	_set_action_strength(_act("sprint"), 1.0 if sprint_on else 0.0)
	_set_action_strength(_act("jump"), 1.0 if jump_on else 0.0)
	_set_action_strength(_act("hop"), 1.0 if hop_on else 0.0)
	if _recording_enabled:
		(
			_records
			. append(
				{
					"tick": tick,
					"move": [snappedf(clamped_x, 0.01), snappedf(clamped_y, 0.01)],
					"yaw": snappedf(clamped_yaw, 0.01),
					"sprint": sprint_on,
					"jump": jump_on,
					"hop": hop_on,
				}
			)
		)


func get_records() -> Array[Dictionary]:
	return _records


func release_all() -> void:
	for action_name: Variant in _held_strengths.keys():
		var name_str: String = str(action_name)
		if _as_float(_held_strengths[action_name], 0.0) > 0.0:
			_send_action(name_str, 0.0)
	_held_strengths.clear()


func _act(logical_name: String) -> String:
	return str(_actions.get(logical_name, logical_name))


func _set_action_strength(action_name: String, strength: float) -> void:
	if action_name.is_empty() or not InputMap.has_action(StringName(action_name)):
		return
	var prev: float = _as_float(_held_strengths.get(action_name, 0.0), 0.0)
	if absf(prev - strength) < 0.02 and (strength > 0.0) == (prev > 0.0):
		return
	_held_strengths[action_name] = strength
	_send_action(action_name, strength)


func _send_action(action_name: String, strength: float) -> void:
	var ev: InputEventAction = InputEventAction.new()
	ev.action = StringName(action_name)
	ev.pressed = strength > 0.0
	ev.strength = strength if strength > 0.0 else 0.0
	Input.parse_input_event(ev)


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
