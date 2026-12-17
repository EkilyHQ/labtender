"""Tool contracts and the small set of JSON Schema constraints used here."""

import re

from .api import JobError

DEVICE = {"type": "string", "pattern": r"^(?:@[0-9a-f]{32}:)?[A-Za-z0-9_-]{1,64}$"}
NODE_ID = {"type":"string","pattern":"^[0-9a-f]{32}$"}
PLAN = {"type": "string", "pattern": r"^[A-Za-z0-9_-]{24}$"}
RECORD = {"type": "integer", "minimum": 1, "maximum": 2**63 - 1}
SLOTS = {"type": "array", "maxItems": 16, "items": {"type": "integer", "minimum": 0, "maximum": 255}}


REVISION = {"type": "integer", "minimum": 0, "maximum": 2**63 - 2}
QUEUE = {"device": DEVICE, "revision": REVISION}
ENTRY = {**QUEUE, "entry": RECORD}
CHANGES = {"remove_queue_item": "removed", "reorder_queue": "reordered",
           "replace_queue_item": "replaced", "move_queue_item": "moved"}


def tool(description, properties=None, required=(), *, effect="read"):
    return {
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties or {},
            "required": list(required),
            "additionalProperties": False,
        },
        "annotations": {
            "readOnlyHint": effect == "read",
            "destructiveHint": effect in ("print", "edit"),
            "idempotentHint": effect == "read",
            "openWorldHint": effect == "print",
        },
    }


TOOLS = {
    "list_files": tool("工作室文件，按 SHA-256 选择原件。", {
        "node": NODE_ID, "offset": {"type":"integer","minimum":0,"maximum":1000000},
        "limit": {"type":"integer","minimum":1,"maximum":50}}),
    "get_compute": tool("查看入口主机或指定 node 的计算能力与任务进度。", {"node": NODE_ID}),
    "slice_file": tool("明确要求后使用工作室文件切片，不开印。id 为本次任务生成的 32 位十六进制唯一编号。", {
        "node": NODE_ID, "id": NODE_ID,
        "sha256":{"type":"string","pattern":"^[0-9a-f]{64}$"},
        "plate":{"type":"integer","minimum":1,"maximum":9999},
        **{k: {"type":"string","maxLength":100} for k in ("model","provider","bed","diameter","material")}
    }, ("id","sha256","plate","model","provider","bed","diameter","material"),effect="queue"),
    "list_devices": tool("查询设备及 ID、在线和排队状态、当前权限。不打开相机。"),
    "get_device_status": tool(
        "查询设备状态、采样时间、告警、温度、供料及模板读数。", {"device": DEVICE}, ("device",)
    ),
    "get_materials": tool(
        "指定设备查询当前槽位或色带。省略时查询耗材库，历史余量不能替代现场核对。", {"device": DEVICE}
    ),
    "get_job_status": tool(
        "查看当前任务和队列，按完整任务名核对。运行或结束均不代表实物验收通过。",
        {"device": DEVICE, "expected_task": {"type": "string", "maxLength": 512}},
        ("device",),
    ),
    "get_print_history": tool(
        "按设备 ID、名称或编号之前的范围查询任务历史。仅已归档的 3D 任务可重打。",
        {
            "device": DEVICE,
            "query": {"type": "string", "maxLength": 128},
            "before": RECORD,
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
        },
    ),
    "get_snapshot": tool(
        "仅按用户明确要求获取一张 3D 打印机现场图。画面可能含私人信息。", {"device": DEVICE}, ("device",)
    ),
    "prepare_job": tool(
        "上传预检，不开印。已上传文件 upload_id、历史 record、队首 entry、工作室 sha256、切片结果 compute_id 五选一。"
        "已切片的多盘 3MF 指定 plate，照片可选 contain 留白或 cover 裁切。展示预览和逐项供料，tool 从 0 计。"
        "无原色时让用户选择同材质槽位。plan_id 仅本次连接短期有效。",
        {
            "device": DEVICE,
            "sha256": {"type":"string","pattern":"^[0-9a-f]{64}$"},
            "source_node": NODE_ID,
            "compute_id": {"type":"string","pattern":"^[0-9a-f]{32}$"},
            "upload_id": {"type": "string", "pattern": r"^[A-Za-z0-9_-]{32}$"},
            "record": RECORD,
            "entry": RECORD,
            "plate": {"type": "integer", "minimum": 1, "maximum": 9999},
            "fit": {"type": "string", "enum": ["contain", "cover"], "default": "contain"},
        },
        ("device",),
        effect="queue",
    ),
    "discard_job": tool(
        "放弃预检，释放临时上传，不更改队列或当前任务。", {"plan_id": PLAN}, ("plan_id",), effect="queue"
    ),
    "enqueue_job": tool(
        "仅按用户要求将预检过的 3D 任务加入看板队尾，不会开印或自动连打。",
        {"plan_id": PLAN},
        ("plan_id",),
        effect="queue",
    ),
    "remove_queue_item": tool(
        "仅在明确要求时删除指定排队项。用 get_job_status 的设备 ID、队列 revision 和条目 ID，不传位置。",
        ENTRY, ENTRY, effect="edit",
    ),
    "reorder_queue": tool(
        "将同一设备的完整队列按 entries 中的队列项 ID 排序，每项恰好一次。使用最新 revision。",
        {**QUEUE, "entries": {"type":"array", "items":RECORD, "minItems":1,
                              "maxItems":100, "uniqueItems":True}},
        ("device", "revision", "entries"), effect="edit",
    ),
    "replace_queue_item": tool(
        "用本次连接在同一设备 prepare_job 预检的新切片或归档原位替换指定排队项。保留位置并返回新 ID，不开印。",
        {**ENTRY, "plan_id":PLAN}, (*ENTRY, "plan_id"), effect="edit",
    ),
    "move_queue_item": tool(
        "把排队项转移到同一看板管理的兼容打印机队尾。须核对两台设备的 ID 和最新 revision。返回两端队列，不开印。",
        {**ENTRY, "target_device":DEVICE, "target_revision":REVISION},
        (*ENTRY, "target_device", "target_revision"), effect="edit",
    ),
    "start_job": tool(
        "实际打印一盘或一张。必须获用户明确授权并完成独立确认表单。"
        "3D 按 filaments 顺序指定 slots 中每个 choices.id，照片省略。回执不明禁止重发。",
        {"plan_id": PLAN, "slots": SLOTS},
        ("plan_id",),
        effect="print",
    ),
}


def permitted(name, mode):
    effect = TOOLS[name]["annotations"]
    if effect["readOnlyHint"]:
        return True
    return mode == "print" or (mode == "queue" and name != "start_job")


def matches(value, spec):
    if spec["type"] == "integer":
        return type(value) is int and spec["minimum"] <= value <= spec["maximum"]
    if spec["type"] == "array":
        return (
            isinstance(value, list)
            and spec.get("minItems", 0) <= len(value) <= spec["maxItems"]
            and all(matches(v, spec["items"]) for v in value)
            and (not spec.get("uniqueItems") or len(set(value)) == len(value))
        )
    return (
        spec["type"] == "string"
        and isinstance(value, str)
        and spec.get("minLength", 0) <= len(value) <= spec.get("maxLength", 4096)
        and ("enum" not in spec or value in spec["enum"])
        and ("pattern" not in spec or re.fullmatch(spec["pattern"], value) is not None)
    )


def validate(name, arguments):
    if not isinstance(name, str) or name not in TOOLS:
        raise JobError("未知的 Labtender 工具")
    schema = TOOLS[name]["inputSchema"]
    if (
        not isinstance(arguments, dict)
        or not set(schema["required"]) <= arguments.keys()
        or not arguments.keys() <= schema["properties"].keys()
        or not all(matches(v, schema["properties"][k]) for k, v in arguments.items())
    ):
        raise JobError(f"{name} 的参数与工具定义不符，请重新核对")
