# -*- coding: utf-8 -*-
"""
Image -> Notion 本地服务（交付版）
运行方式: python server.py
默认监听: http://127.0.0.1:5678
设置页面: http://127.0.0.1:5678/settings
"""

from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import hashlib
import html
import json
import mimetypes
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_PORT = 5678
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
IMAGE_CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".image_cache")
NOTION_API_VERSION = "2022-06-28"
NOTION_FILE_API_VERSION = "2026-03-11"
FILE_UPLOAD_TIMEOUT_SECONDS = 25
FILE_UPLOAD_POLL_INTERVAL_SECONDS = 1
_DEFAULT_TOKEN = ""
_DEFAULT_DB_ID = ""
DEFAULT_SOURCE_NAME = "Google Images"
SOURCE_OPTIONS = [
    {"name": DEFAULT_SOURCE_NAME, "color": "blue"},
]
FIELD_ORDER = ["url", "source", "category", "image"]
FIELD_INDEX = {key: index for index, key in enumerate(FIELD_ORDER)}
TYPE_LABELS = {
    "title": "标题",
    "select": "单选",
    "rich_text": "文本",
    "files": "文件",
    "url": "网址",
}
FIELD_SPECS = {
    "url": {
        "label": "URL",
        "description": "原网页链接，始终写入 Notion 标题列",
        "default_name": "URL",
        "allowed_types": ["title"],
        "default_type": "title",
        "required": True,
        "default_enabled": True,
        "default_order": 10,
    },
    "source": {
        "label": "来源",
        "description": "图片来源页面，如 Google Images",
        "default_name": "来源",
        "allowed_types": ["select", "rich_text"],
        "default_type": "select",
        "required": True,
        "default_enabled": True,
        "default_order": 20,
    },
    "category": {
        "label": "分类",
        "description": "书签弹窗中输入的分类标签",
        "default_name": "分类",
        "allowed_types": ["select", "rich_text"],
        "default_type": "select",
        "required": False,
        "default_enabled": True,
        "default_order": 30,
    },
    "image": {
        "label": "图片",
        "description": "当前选中的大图链接",
        "default_name": "图片",
        "allowed_types": ["files", "url", "rich_text"],
        "default_type": "files",
        "required": False,
        "default_enabled": True,
        "default_order": 40,
    },
}
APP_CONFIG = {}
NOTION_TOKEN = ""
DATABASE_ID = ""
FIELD_MAPPINGS = {}
CONFIGURED_PORT = DEFAULT_PORT
ACTIVE_PORT = DEFAULT_PORT


def normalize_database_id(value):
    value = (value or "").strip()
    if not value:
        return ""
    match = re.search(
        r"([0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})",
        value,
    )
    if not match:
        return ""
    return match.group(1).replace("-", "")


def normalize_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def type_label(type_name):
    return TYPE_LABELS.get(type_name, type_name)


def get_default_field_mappings():
    mappings = {}
    for logical_key in FIELD_ORDER:
        spec = FIELD_SPECS[logical_key]
        mappings[logical_key] = {
            "logical_key": logical_key,
            "label": spec["label"],
            "description": spec["description"],
            "notion_name": spec["default_name"],
            "notion_type": spec["default_type"],
            "init_order": spec["default_order"],
            "enabled": spec["default_enabled"] or spec["required"],
            "required": spec["required"],
            "allowed_types": list(spec["allowed_types"]),
        }
    return mappings


def normalize_field_mapping(logical_key, raw_field):
    spec = FIELD_SPECS[logical_key]
    raw_field = raw_field if isinstance(raw_field, dict) else {}

    notion_name = str(raw_field.get("notion_name", "")).strip()
    if "notion_name" not in raw_field and not notion_name:
        notion_name = spec["default_name"]

    notion_type = str(raw_field.get("notion_type", "")).strip()
    if notion_type not in spec["allowed_types"]:
        notion_type = spec["default_type"]

    try:
        init_order = int(raw_field.get("init_order", spec["default_order"]))
    except (TypeError, ValueError):
        init_order = spec["default_order"]
    if init_order <= 0:
        init_order = spec["default_order"]

    if "enabled" in raw_field:
        enabled = normalize_bool(raw_field.get("enabled"))
    else:
        enabled = spec["default_enabled"]
    if spec["required"]:
        enabled = True

    return {
        "logical_key": logical_key,
        "label": spec["label"],
        "description": spec["description"],
        "notion_name": notion_name,
        "notion_type": notion_type,
        "init_order": init_order,
        "enabled": enabled,
        "required": spec["required"],
        "allowed_types": list(spec["allowed_types"]),
    }


def normalize_field_mappings(raw_mappings):
    raw_mappings = raw_mappings if isinstance(raw_mappings, dict) else {}
    mappings = {}
    for logical_key in FIELD_ORDER:
        mappings[logical_key] = normalize_field_mapping(logical_key, raw_mappings.get(logical_key))
    return mappings


def parse_port_input(value):
    value = str(value or "").strip()
    if not value:
        return None
    if not re.fullmatch(r"\d+", value):
        return None
    port = int(value)
    if 1 <= port <= 65535:
        return port
    return None


def normalize_port(value):
    parsed = parse_port_input(value)
    if parsed is None:
        return DEFAULT_PORT
    return parsed


def normalize_config(raw_config):
    raw_config = raw_config if isinstance(raw_config, dict) else {}
    return {
        "token": str(raw_config.get("token", "")).strip(),
        "database_id": normalize_database_id(
            raw_config.get("database_id") or raw_config.get("database_value") or ""
        ),
        "port": normalize_port(raw_config.get("port", DEFAULT_PORT)),
        "field_mappings": normalize_field_mappings(raw_config.get("field_mappings")),
    }


def apply_config(config):
    global APP_CONFIG, NOTION_TOKEN, DATABASE_ID, FIELD_MAPPINGS, CONFIGURED_PORT
    normalized = normalize_config(config)
    APP_CONFIG = normalized
    NOTION_TOKEN = normalized["token"]
    DATABASE_ID = normalized["database_id"]
    FIELD_MAPPINGS = normalized["field_mappings"]
    CONFIGURED_PORT = normalized["port"]


def load_config():
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return normalize_config(json.load(f))
        except Exception:
            pass
    return normalize_config({"token": _DEFAULT_TOKEN, "database_id": _DEFAULT_DB_ID, "port": DEFAULT_PORT})


def save_config(config):
    normalized = normalize_config(config)
    stored = {
        "token": normalized["token"],
        "database_id": normalized["database_id"],
        "port": normalized["port"],
        "field_mappings": {},
    }
    for logical_key in FIELD_ORDER:
        cfg = normalized["field_mappings"][logical_key]
        stored["field_mappings"][logical_key] = {
            "notion_name": cfg["notion_name"],
            "notion_type": cfg["notion_type"],
            "init_order": cfg["init_order"],
            "enabled": cfg["enabled"],
        }

    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(stored, f, ensure_ascii=False, indent=2)


def validate_config(config):
    token = config["token"]
    database_id = config["database_id"]
    field_mappings = config["field_mappings"]
    port = config["port"]

    if not token:
        return False, "Token 不能为空"
    if not database_id:
        return False, "数据库 URL/ID 格式不正确"
    if not isinstance(port, int) or not (1 <= port <= 65535):
        return False, "端口必须是 1 到 65535 之间的整数"

    seen_names = {}
    for logical_key in FIELD_ORDER:
        cfg = field_mappings[logical_key]
        spec = FIELD_SPECS[logical_key]

        if cfg["required"] and not cfg["enabled"]:
            return False, f"{cfg['label']} 为必填字段，不能关闭"
        if cfg["notion_type"] not in spec["allowed_types"]:
            return False, f"{cfg['label']} 的字段类型不受支持"
        if cfg["init_order"] <= 0:
            return False, f"{cfg['label']} 的初始化顺序必须大于 0"
        if cfg["enabled"]:
            if not cfg["notion_name"]:
                return False, f"{cfg['label']} 的 Notion 列名不能为空"
            if cfg["notion_name"] in seen_names:
                return False, f"启用字段的列名不能重复：{cfg['notion_name']}"
            seen_names[cfg["notion_name"]] = cfg["label"]

    return True, ""


def is_configured():
    return bool(NOTION_TOKEN and DATABASE_ID)


def mask_value(value, head=8, tail=4):
    if not value:
        return "(empty)"
    if len(value) <= head + tail:
        return value
    return value[:head] + "..." + value[-tail:]


def notion_request(path, method="GET", payload=None, notion_version=NOTION_API_VERSION):
    headers = {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Notion-Version": notion_version,
    }
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(
        f"https://api.notion.com/v1/{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req) as resp:
            raw = resp.read()
            return True, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        return False, e.read().decode("utf-8", errors="replace")
    except Exception as e:
        return False, str(e)


def is_http_image_url(value):
    value = (value or "").strip()
    return bool(re.match(r"^https?://", value, re.I))


def is_google_tbn_image_url(value):
    parsed = urllib.parse.urlparse((value or "").strip())
    return parsed.hostname == "encrypted-tbn0.gstatic.com"


def image_extension_from_path(value):
    if not value:
        return ""
    parsed = urllib.parse.urlparse(value)
    _, ext = os.path.splitext(parsed.path or "")
    ext = (ext or "").lower()
    return ext if ext in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".svg", ".avif"} else ""


def needs_image_proxy(value):
    return is_http_image_url(value) and not image_extension_from_path(value)


def should_import_image_to_notion(value):
    if not is_http_image_url(value):
        return False
    ext = image_extension_from_path(value)
    if ext in {".webp", ".svg", ".avif"}:
        return True
    return not ext or is_google_tbn_image_url(value)


def guess_image_extension(content_type, url=""):
    content_type = (content_type or "").split(";", 1)[0].strip().lower()
    mapping = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/bmp": ".bmp",
        "image/svg+xml": ".svg",
        "image/avif": ".avif",
    }
    if content_type in mapping:
        return mapping[content_type]
    guessed = mimetypes.guess_extension(content_type or "") or ""
    if guessed in {".jpe"}:
        guessed = ".jpg"
    if guessed:
        return guessed
    return image_extension_from_path(url) or ".img"


def fetch_remote_content_type(url):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (ImageToNotion/1.0)",
            "Accept": "image/*,*/*;q=0.8",
        },
        method="HEAD",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.headers.get("Content-Type", ""), resp.geturl()
    except Exception:
        return "", url


def fetch_remote_image(url):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (ImageToNotion/1.0)",
            "Accept": "image/*,*/*;q=0.8",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = resp.read()
        content_type = resp.headers.get("Content-Type", "")
        final_url = resp.geturl()
    if not body:
        raise ValueError("远程图片内容为空")
    if not (content_type or "").lower().startswith("image/"):
        raise ValueError(f"远程资源不是图片类型: {content_type or 'unknown'}")
    return {
        "body": body,
        "content_type": content_type,
        "final_url": final_url,
    }


def ensure_image_cache_dir():
    os.makedirs(IMAGE_CACHE_DIR, exist_ok=True)


def store_cached_image(source_url, body, extension):
    ensure_image_cache_dir()
    digest = hashlib.sha1(source_url.encode("utf-8")).hexdigest()
    safe_ext = extension if extension.startswith(".") else f".{extension}"
    file_name = f"{digest}{safe_ext}"
    file_path = os.path.join(IMAGE_CACHE_DIR, file_name)
    with open(file_path, "wb") as f:
        f.write(body)
    return file_name, file_path


def build_proxy_image_url(file_name):
    return f"http://127.0.0.1:{ACTIVE_PORT}/image-proxy/{urllib.parse.quote(file_name)}"


def normalize_image_url_for_notion(value):
    value = (value or "").strip()
    if not value or not needs_image_proxy(value):
        return value
    fetched = fetch_remote_image(value)
    extension = guess_image_extension(fetched["content_type"], fetched["final_url"] or value)
    file_name, _ = store_cached_image(value, fetched["body"], extension)
    return build_proxy_image_url(file_name)


def build_upload_filename(image_url, content_type=""):
    parsed = urllib.parse.urlparse((image_url or "").strip())
    base_name = os.path.basename(parsed.path or "") or "image"
    if "." not in base_name:
        if not content_type:
            content_type, image_url = fetch_remote_content_type(image_url)
        base_name += guess_image_extension(content_type, image_url)
    return base_name


def create_external_file_import(image_url):
    payload = {
        "mode": "external_url",
        "external_url": image_url,
        "filename": build_upload_filename(image_url),
    }
    return notion_request(
        "file_uploads",
        method="POST",
        payload=payload,
        notion_version=NOTION_FILE_API_VERSION,
    )


def retrieve_file_upload(file_upload_id):
    return notion_request(
        f"file_uploads/{file_upload_id}",
        method="GET",
        notion_version=NOTION_FILE_API_VERSION,
    )


def wait_for_file_upload(file_upload_id):
    deadline = time.time() + FILE_UPLOAD_TIMEOUT_SECONDS
    last_status = "pending"
    while time.time() < deadline:
        ok, result = retrieve_file_upload(file_upload_id)
        if not ok:
            return False, result
        status = result.get("status", "")
        last_status = status or last_status
        if status == "uploaded":
            return True, result
        if status in {"failed", "expired"}:
            return False, result.get("file_import_result") or result.get("status") or "文件导入失败"
        time.sleep(FILE_UPLOAD_POLL_INTERVAL_SECONDS)
    return False, f"等待文件导入超时（最后状态：{last_status}）"


def import_image_to_notion(image_url):
    ok, result = create_external_file_import(image_url)
    if not ok:
        return False, result
    file_upload_id = result.get("id")
    if not file_upload_id:
        return False, "未获取到 Notion file upload id"
    ok, upload_result = wait_for_file_upload(file_upload_id)
    if not ok:
        return False, upload_result
    return True, file_upload_id


def build_files_property_value(field_cfg, value):
    value = (value or "").strip()
    if not value:
        return None
    if field_cfg.get("logical_key") == "image" and should_import_image_to_notion(value):
        ok, file_upload_id = import_image_to_notion(value)
        if not ok:
            raise ValueError("图片导入 Notion 失败: " + str(file_upload_id))
        return {
            "files": [
                {"name": field_cfg["label"], "type": "file_upload", "file_upload": {"id": file_upload_id}}
            ]
        }
    return {
        "files": [
            {"name": field_cfg["label"], "type": "external", "external": {"url": value}}
        ]
    }


def append_original_image_link_block(page_id, image_url):
    image_url = (image_url or "").strip()
    if not page_id or not is_http_image_url(image_url):
        return True, None
    return notion_request(
        f"blocks/{page_id}/children",
        method="PATCH",
        payload={
            "children": [
                {
                    "object": "block",
                    "type": "paragraph",
                    "paragraph": {
                        "rich_text": [
                            {"type": "text", "text": {"content": "原始图片链接："}},
                            {"type": "text", "text": {"content": image_url, "link": {"url": image_url}}},
                        ]
                    },
                }
            ]
        },
    )


def fetch_database_info():
    return notion_request(f"databases/{DATABASE_ID}")


def update_database_properties(properties_payload):
    return notion_request(
        f"databases/{DATABASE_ID}",
        method="PATCH",
        payload={"properties": properties_payload},
    )


def get_title_property_name(properties):
    for name, prop in properties.items():
        if prop.get("type") == "title":
            return name
    return ""


def get_property_by_name(properties, notion_name):
    return properties.get(notion_name)


def sort_fields_for_init(field_mappings):
    return sorted(
        field_mappings.items(),
        key=lambda item: (item[1]["init_order"], FIELD_INDEX[item[0]]),
    )


def build_property_definition(field_cfg):
    notion_type = field_cfg["notion_type"]
    if notion_type == "title":
        return {"title": {}}
    if notion_type == "select":
        if field_cfg["logical_key"] == "source":
            return {"select": {"options": list(SOURCE_OPTIONS)}}
        return {"select": {}}
    if notion_type == "rich_text":
        return {"rich_text": {}}
    if notion_type == "files":
        return {"files": {}}
    if notion_type == "url":
        return {"url": {}}
    return None


def encode_property_value(field_cfg, value):
    notion_type = field_cfg["notion_type"]
    if notion_type == "title":
        return {"title": [{"text": {"content": value or ""}}]}
    if not value:
        return None
    if notion_type == "select":
        return {"select": {"name": value}}
    if notion_type == "rich_text":
        return {"rich_text": [{"text": {"content": value}}]}
    if notion_type == "files":
        return build_files_property_value(field_cfg, value)
    if notion_type == "url":
        return {"url": value}
    return None


def build_missing_columns_message(missing_fields):
    parts = []
    for field_cfg in missing_fields:
        parts.append(
            f"{field_cfg['label']}（列名：{field_cfg['notion_name']}，类型：{type_label(field_cfg['notion_type'])}）"
        )
    return "数据库缺少字段：" + "、".join(parts) + "。请回设置页执行“按当前设置一键初始化表头”。"


def build_type_mismatch_message(mismatches):
    parts = []
    for field_cfg, actual_type in mismatches:
        parts.append(
            f"{field_cfg['label']}（列名：{field_cfg['notion_name']}，期望：{type_label(field_cfg['notion_type'])}，实际：{type_label(actual_type)}）"
        )
    return "字段类型不匹配：" + "、".join(parts) + "。请调整字段设置或修改 Notion 数据库类型后再试。"


def build_mapping_conflict_message(conflicts, title_name):
    parts = []
    for field_cfg in conflicts:
        parts.append(f"{field_cfg['label']} -> {field_cfg['notion_name']}")
    return (
        "字段映射冲突：" + "、".join(parts) +
        f"。这些字段指向了当前标题列“{title_name}”，请在设置页改成其他列名。"
    )


def format_init_message(created, updated, skipped, warnings):
    parts = []
    if updated:
        parts.append("已更新：" + "、".join(updated))
    if created:
        parts.append("已创建：" + "、".join(created))
    if skipped:
        parts.append("已跳过：" + "、".join(skipped))
    if warnings:
        parts.append("注意：" + "；".join(warnings))
    if not parts:
        return "表头已完整，无需修改"
    return "；".join(parts)


def validate_field_mappings_against_database(db_properties, field_mappings, payload_values):
    title_name = get_title_property_name(db_properties)
    if not title_name:
        return False, "未找到标题列，无法写入数据库", None

    resolved_fields = {
        "url": {
            "name": title_name,
            "config": field_mappings["url"],
        }
    }
    missing_fields = []
    mismatches = []
    conflicts = []

    for logical_key, field_cfg in field_mappings.items():
        if logical_key == "url" or not field_cfg["enabled"]:
            continue

        value = payload_values.get(logical_key, "")
        should_write = field_cfg["required"] or bool(value)
        if not should_write:
            continue

        if field_cfg["notion_name"] == title_name:
            conflicts.append(field_cfg)
            continue

        prop = get_property_by_name(db_properties, field_cfg["notion_name"])
        if not prop:
            missing_fields.append(field_cfg)
            continue

        actual_type = prop.get("type")
        if actual_type != field_cfg["notion_type"]:
            mismatches.append((field_cfg, actual_type))
            continue

        resolved_fields[logical_key] = {
            "name": field_cfg["notion_name"],
            "config": field_cfg,
        }

    if conflicts:
        return False, build_mapping_conflict_message(conflicts, title_name), None
    if missing_fields:
        return False, build_missing_columns_message(missing_fields), None
    if mismatches:
        return False, build_type_mismatch_message(mismatches), None

    return True, "", resolved_fields


def init_database_schema(field_mappings=None):
    if not is_configured():
        return False, "请先在设置页填写 Token 和数据库 URL/ID"

    if field_mappings is None:
        field_mappings = FIELD_MAPPINGS
    field_mappings = normalize_field_mappings(field_mappings)

    ok, db_info = fetch_database_info()
    if not ok:
        return False, "读取数据库失败: " + db_info

    properties = db_info.get("properties", {})
    title_name = get_title_property_name(properties)
    if not title_name:
        return False, "未找到标题列，无法初始化该数据库"

    created = []
    updated = []
    skipped = []
    warnings = []

    url_cfg = field_mappings["url"]
    target_title_name = url_cfg["notion_name"]
    if target_title_name and target_title_name != title_name:
        target_prop = get_property_by_name(properties, target_title_name)
        if target_prop is None:
            ok, result = update_database_properties({title_name: {"name": target_title_name}})
            if ok:
                updated.append(f"标题列改名为 {target_title_name}")
                title_name = target_title_name
                properties[target_title_name] = {"type": "title"}
                properties.pop(url_cfg["notion_name"], None)
            else:
                warnings.append(f"标题列未改名（{result}）")
        elif target_prop.get("type") == "title":
            title_name = target_title_name
            skipped.append(f"标题列已是 {target_title_name}")
        else:
            warnings.append(
                f"标题列保留为“{title_name}”，因为已存在同名字段“{target_title_name}”"
            )

    for logical_key, field_cfg in sort_fields_for_init(field_mappings):
        if logical_key == "url":
            continue
        if not field_cfg["enabled"]:
            skipped.append(f"{field_cfg['label']} 已关闭")
            continue

        notion_name = field_cfg["notion_name"]
        existing_prop = get_property_by_name(properties, notion_name)
        if existing_prop:
            actual_type = existing_prop.get("type")
            if actual_type == field_cfg["notion_type"]:
                skipped.append(f"{field_cfg['label']} 已存在")
            else:
                warnings.append(
                    f"{field_cfg['label']} 类型不匹配（{notion_name}: 期望 {type_label(field_cfg['notion_type'])}，实际 {type_label(actual_type)}）"
                )
            continue

        definition = build_property_definition(field_cfg)
        if not definition:
            warnings.append(f"{field_cfg['label']} 的类型暂不支持自动创建")
            continue

        ok, result = update_database_properties({notion_name: definition})
        if ok:
            created.append(
                f"{field_cfg['label']} -> {notion_name}（{type_label(field_cfg['notion_type'])}）"
            )
            properties[notion_name] = {"type": field_cfg["notion_type"]}
        else:
            warnings.append(f"{field_cfg['label']} 创建失败（{result}）")

    return True, format_init_message(created, updated, skipped, warnings)


def add_to_notion(url, main_image, tag, source):
    if not is_configured():
        return False, "请先在设置页填写 Token 和数据库 URL/ID"

    payload_values = {
        "url": url or "",
        "source": source or DEFAULT_SOURCE_NAME,
        "category": tag or "",
        "image": main_image or "",
    }

    ok, db_info = fetch_database_info()
    if not ok:
        return False, "读取数据库失败: " + db_info

    db_properties = db_info.get("properties", {})
    ok, message, resolved_fields = validate_field_mappings_against_database(
        db_properties,
        FIELD_MAPPINGS,
        payload_values,
    )
    if not ok:
        return False, message

    props = {}
    for logical_key, _field_cfg in sort_fields_for_init(FIELD_MAPPINGS):
        resolved = resolved_fields.get(logical_key)
        if not resolved:
            continue
        try:
            encoded = encode_property_value(resolved["config"], payload_values.get(logical_key, ""))
        except Exception as e:
            return False, str(e)
        if encoded is not None:
            props[resolved["name"]] = encoded

    ok, result = notion_request(
        "pages",
        method="POST",
        payload={"parent": {"database_id": DATABASE_ID}, "properties": props},
    )
    if not ok:
        return False, result
    page_id = result.get("id", "")
    block_ok, block_result = append_original_image_link_block(page_id, main_image)
    if not block_ok:
        return False, "页面已创建，但追加原始图片链接失败: " + str(block_result)
    return True, page_id


def build_type_options_html(logical_key, current_type):
    options = []
    for type_name in FIELD_SPECS[logical_key]["allowed_types"]:
        selected = " selected" if type_name == current_type else ""
        options.append(
            f'<option value="{type_name}"{selected}>{html.escape(type_label(type_name))}</option>'
        )
    return "".join(options)


def build_field_rows_html(field_mappings):
    rendered_rows = []
    for logical_key, field_cfg in sort_fields_for_init(field_mappings):
        enabled_checked = " checked" if field_cfg["enabled"] else ""
        if field_cfg["required"]:
            enabled_html = (
                f'<span class="fixed-flag">必填</span>'
                f'<input type="hidden" name="enabled_{logical_key}" value="1" />'
            )
        else:
            enabled_html = (
                f'<label class="checkbox">'
                f'<input type="checkbox" name="enabled_{logical_key}" value="1"{enabled_checked} /> 启用'
                f'</label>'
            )

        rendered_rows.append(
            f'''
<div class="mapping-row">
  <div class="mapping-head">
    <div class="mapping-title">{html.escape(field_cfg["label"])}</div>
    <div class="mapping-desc">{html.escape(field_cfg["description"])}</div>
  </div>
  <div class="mapping-grid">
    <div class="field compact">
      <label>Notion 列名</label>
      <input name="notion_name_{logical_key}" type="text" value="{html.escape(field_cfg["notion_name"], quote=True)}" autocomplete="off" spellcheck="false" />
    </div>
    <div class="field compact">
      <label>字段类型</label>
      <select name="notion_type_{logical_key}">
        {build_type_options_html(logical_key, field_cfg["notion_type"])}
      </select>
    </div>
    <div class="field compact small-field">
      <label>初始化顺序</label>
      <input name="init_order_{logical_key}" type="number" min="1" step="1" value="{field_cfg["init_order"]}" />
    </div>
    <div class="field compact small-field">
      <label>是否启用</label>
      {enabled_html}
    </div>
  </div>
</div>'''
        )
    return "".join(rendered_rows)


AUTO_CLOSE_HTML = """<!DOCTYPE html><html><head><meta charset=\"utf-8\">
<style>body{font-family:sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;margin:0;background:__BG__}.box{color:#fff;font-size:18px;padding:24px 40px;border-radius:12px;background:__BG__;text-align:center}</style></head>
<body><div class=\"box\">__MSG__<br><small style=\"opacity:.7\">此标签页将自动关闭</small></div>
<script>setTimeout(function(){window.close();},1500);</script></body></html>"""

SETTINGS_HTML = """<!DOCTYPE html>
<html><head><meta charset=\"utf-8\"><title>Image -&gt; Notion 配置</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#f5f5f5;display:flex;align-items:center;justify-content:center;min-height:100vh;padding:24px}
.card{background:#fff;border-radius:16px;padding:36px 40px;width:820px;max-width:100%;box-shadow:0 4px 24px rgba(0,0,0,.1)}
h1{font-size:22px;color:#1a1a1a;margin-bottom:6px}
.sub{font-size:13px;color:#888;margin-bottom:22px;line-height:1.6}
.section-title{font-size:15px;font-weight:600;color:#333;margin-bottom:12px}
.field{margin-bottom:20px}
.field.compact{margin-bottom:0}
label{display:block;font-size:13px;color:#555;font-weight:500;margin-bottom:6px}
input,select{width:100%;padding:10px 12px;border:1.5px solid #ddd;border-radius:8px;font-size:14px;outline:none;transition:border .2s;background:#fff}
input:focus,select:focus{border-color:#0a7c42}
.hint{font-size:11px;color:#aaa;margin-top:5px;line-height:1.5}
.btn-row{display:flex;gap:10px;margin-top:18px;flex-wrap:wrap}
.btn{padding:11px 16px;border:none;border-radius:8px;font-size:14px;cursor:pointer;font-weight:500}
.btn-save{background:#0a7c42;color:#fff}
.btn-save:hover{background:#07622f}
.btn-init{background:#1a73e8;color:#fff}
.btn-init:hover{background:#1558b0}
.btn-init:disabled{background:#9fb9df;cursor:not-allowed}
.divider{border:none;border-top:1px solid #eee;margin:26px 0 22px}
.msg{margin-top:16px;padding:10px 14px;border-radius:8px;font-size:13px;line-height:1.6}
.msg.ok{background:#e8f5e9;color:#1b5e20}
.msg.err{background:#fce4ec;color:#880e4f}
.note{font-size:12px;color:#777;line-height:1.7;margin-top:12px}
.mapping-row{border:1px solid #eee;border-radius:12px;padding:16px;margin-bottom:12px;background:#fafafa}
.mapping-head{margin-bottom:12px}
.mapping-title{font-size:14px;font-weight:600;color:#222}
.mapping-desc{font-size:12px;color:#777;margin-top:4px;line-height:1.5}
.mapping-grid{display:grid;grid-template-columns:2.1fr 1.2fr .8fr .8fr;gap:12px;align-items:end}
.small-field{min-width:120px}
.checkbox{display:flex;align-items:center;gap:8px;height:42px;color:#444;font-size:13px}
.checkbox input{width:auto;margin:0}
.fixed-flag{display:inline-flex;align-items:center;justify-content:center;height:42px;padding:0 12px;border-radius:8px;background:#eef6ef;color:#0a7c42;font-size:13px;font-weight:600}
.tip-box{font-size:12px;color:#666;background:#f7f7f7;border-radius:8px;padding:10px 12px;line-height:1.8}
@media (max-width: 760px){
  .card{padding:24px 18px}
  .mapping-grid{grid-template-columns:1fr}
}
</style></head>
<body><div class=\"card\">
<h1>Image -&gt; Notion 配置</h1>
<p class=\"sub\">交付版不内置任何凭据。请由使用者填写自己的 Notion Integration Token 和数据库 URL/ID，并根据需要调整字段名、字段类型和初始化顺序。第一版默认场景为 Google Images，同时保留后续扩展到其他图片页面的空间。</p>
__CONFIG_NOTICE__
<form id=\"settingsForm\" method=\"POST\" action=\"/settings\">
<div class=\"section-title\">基础配置</div>
<div class=\"field\">
  <label>Notion Integration Token</label>
  <input name=\"token\" type=\"password\" value=\"__TOKEN__\" placeholder=\"ntn_...\" autocomplete=\"off\" spellcheck=\"false\" />
  <div class=\"hint\">在 notion.so/my-integrations 中创建并复制。</div>
</div>
<div class=\"field\">
  <label>数据库 URL 或 ID</label>
  <input name=\"database_value\" type=\"text\" value=\"__DATABASE_ID__\" placeholder=\"粘贴 Notion 数据库 URL 或 32 位 ID\" autocomplete=\"off\" spellcheck=\"false\" />
  <div class=\"hint\">支持完整数据库链接，程序会自动提取 database id。</div>
</div>

<div class=\"field\">
  <label>本地服务端口</label>
  <input name=\"port\" type=\"number\" min=\"1\" max=\"65535\" step=\"1\" value=\"__PORT__\" placeholder=\"5678\" autocomplete=\"off\" spellcheck=\"false\" />
  <div class=\"hint\">默认是 5678。修改后需要重启服务才能生效，同时要重新生成并替换浏览器书签。</div>
</div>

<hr class=\"divider\">
<div class=\"section-title\">字段设置</div>
__FIELDS_HTML__
<div class=\"tip-box\">“初始化顺序”只影响程序创建缺失字段时的执行顺序和设置页中的展示顺序，不保证改变 Notion 中已有列的显示顺序。对于已存在但类型不匹配的字段，程序只会提示，不会强制修改类型。</div>

<div class=\"btn-row\">
  <button type=\"submit\" class=\"btn btn-save\">保存配置和字段设置</button>
  <button type=\"button\" class=\"btn btn-init\" id=\"initBtn\" onclick=\"applyInit(event)\">按当前设置一键初始化表头</button>
</div>
__STATUS_MSG__
<div id=\"initMsg\"></div>
</form>
<div class=\"note\">建议首次使用顺序：先保存配置和字段设置，再点击“按当前设置一键初始化表头”，最后在 Google Images 中点击图片打开右侧预览后再使用书签。</div>

<script>
function applyInit(e) {
  e.preventDefault();
  var btn = document.getElementById('initBtn');
  var msg = document.getElementById('initMsg');
  var form = document.getElementById('settingsForm');
  var data = new URLSearchParams(new FormData(form));
  btn.disabled = true;
  btn.textContent = '设置中...';
  msg.innerHTML = '';
  fetch('/init-db', {
    method: 'POST',
    headers: {'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8'},
    body: data.toString()
  }).then(function(r){return r.json();}).then(function(d){
    btn.disabled = false;
    btn.textContent = '按当前设置一键初始化表头';
    msg.innerHTML = '<div class="msg ' + (d.ok ? 'ok' : 'err') + '">' + (d.ok ? '✓ ' : '✗ ') + escapeHtml(d.msg) + '</div>';
  }).catch(function(err){
    btn.disabled = false;
    btn.textContent = '按当前设置一键初始化表头';
    msg.innerHTML = '<div class="msg err">请求失败: ' + escapeHtml(String(err)) + '</div>';
  });
}

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/\"/g, '&quot;')
    .replace(/'/g, '&#39;');
}
</script>
</div></body></html>"""

apply_config(load_config())


class Handler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        self.send_response(200)
        self._cors()
        self.end_headers()

    def do_GET(self):
        from urllib.parse import parse_qs, unquote, urlparse

        parsed = urlparse(self.path)
        if parsed.path.startswith("/image-proxy/"):
            self._serve_cached_image(parsed.path[len("/image-proxy/"):])
            return
        if parsed.path == "/settings" or (parsed.path == "/" and not parse_qs(parsed.query).get("d")):
            self._show_settings()
            return

        if parsed.path == "/init-db":
            ok, msg = init_database_schema()
            print(f"\n[初始化表头] {'OK' if ok else 'FAIL'}: {msg}", flush=True)
            self._respond(200, {"ok": ok, "msg": msg})
            return

        qs = parse_qs(parsed.query)
        raw = qs.get("d", [""])[0]
        if not raw:
            self._html(400, self._auto_close_html("#c0392b", "缺少数据"))
            return

        try:
            data = json.loads(unquote(raw))
        except Exception:
            self._html(400, self._auto_close_html("#c0392b", "数据解析失败"))
            return

        url = data.get("url", "")
        main_image = data.get("mainImage", "")
        tag = data.get("tag", "")
        source = data.get("source", DEFAULT_SOURCE_NAME)

        print(f"\n[+] {source} (GET)", flush=True)
        print(f"    URL:  {url}", flush=True)
        print(f"    图片: {main_image}", flush=True)
        print(f"    分类: {tag}", flush=True)

        ok, result = add_to_notion(url, main_image, tag, source)
        if ok:
            print(f"    OK -> {result}", flush=True)
            self._html(200, self._auto_close_html("#0a7c42", "已保存到 Notion"))
        else:
            print(f"    FAIL -> {result}", flush=True)
            self._html(500, self._auto_close_html("#c0392b", "保存失败"))

    def do_POST(self):
        from urllib.parse import urlparse

        parsed = urlparse(self.path)
        if parsed.path == "/settings":
            self._save_settings()
            return
        if parsed.path == "/init-db":
            self._save_and_init_settings()
            return

        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        try:
            data = json.loads(body)
        except Exception:
            self._respond(400, {"error": "invalid json"})
            return

        url = data.get("url", "")
        main_image = data.get("mainImage", "")
        tag = data.get("tag", "")
        source = data.get("source", DEFAULT_SOURCE_NAME)

        print(f"\n[+] {source}", flush=True)
        print(f"    URL:  {url}", flush=True)
        print(f"    图片: {main_image}", flush=True)
        print(f"    分类: {tag}", flush=True)

        ok, result = add_to_notion(url, main_image, tag, source)
        if ok:
            print(f"    OK -> {result}", flush=True)
            self._respond(200, {"status": "ok"})
        else:
            print(f"    FAIL -> {result}", flush=True)
            self._respond(500, {"status": "error", "detail": result})

    def _show_settings(self, status_message="", status_kind="ok"):
        config_notice = ""
        if not is_configured():
            config_notice = self._notice_html(
                "首次使用请先填写 Token 和数据库 URL/ID，并根据需要调整字段设置。",
                "err",
            )

        page = SETTINGS_HTML
        page = page.replace("__TOKEN__", html.escape(NOTION_TOKEN or "", quote=True))
        page = page.replace("__DATABASE_ID__", html.escape(DATABASE_ID or "", quote=True))
        page = page.replace("__PORT__", str(CONFIGURED_PORT))
        page = page.replace("__FIELDS_HTML__", build_field_rows_html(FIELD_MAPPINGS))
        page = page.replace("__STATUS_MSG__", self._notice_html(status_message, status_kind))
        page = page.replace("__CONFIG_NOTICE__", config_notice)
        self._html(200, page)

    def _read_form_params(self):
        from urllib.parse import parse_qs

        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length).decode("utf-8")
        return parse_qs(body, keep_blank_values=True)

    def _build_raw_mappings_from_params(self, params):
        raw_mappings = {}
        for logical_key in FIELD_ORDER:
            spec = FIELD_SPECS[logical_key]
            raw_mappings[logical_key] = {
                "notion_name": (params.get(f"notion_name_{logical_key}", [""])[0] or "").strip(),
                "notion_type": (params.get(f"notion_type_{logical_key}", [""])[0] or "").strip(),
                "init_order": (params.get(f"init_order_{logical_key}", [""])[0] or "").strip(),
                "enabled": True if spec["required"] else (params.get(f"enabled_{logical_key}", [""])[0] == "1"),
            }
        return raw_mappings

    def _build_config_from_params(self, params):
        token = (params.get("token", [""])[0] or "").strip()
        database_value = (params.get("database_value", [""])[0] or "").strip()
        port_value = (params.get("port", [""])[0] or "").strip()
        database_id = normalize_database_id(database_value)
        port = parse_port_input(port_value)
        if port is None:
            config = normalize_config(
                {
                    "token": token,
                    "database_id": database_id,
                    "port": CONFIGURED_PORT,
                    "field_mappings": self._build_raw_mappings_from_params(params),
                }
            )
            return False, "端口必须是 1 到 65535 之间的整数", config

        raw_mappings = self._build_raw_mappings_from_params(params)

        config = normalize_config(
            {
                "token": token,
                "database_id": database_id,
                "port": port,
                "field_mappings": raw_mappings,
            }
        )
        ok, message = validate_config(config)
        if not ok:
            return False, message, config
        return True, "", config

    def _save_settings(self):
        previous_port = CONFIGURED_PORT
        ok, message, config = self._build_config_from_params(self._read_form_params())
        if not ok:
            self._show_settings(message, "err")
            return

        apply_config(config)
        save_config(config)
        print(
            f"\n[配置已更新] Token: {mask_value(NOTION_TOKEN)}  DB: {mask_value(DATABASE_ID)}  Port: {CONFIGURED_PORT}",
            flush=True,
        )
        if config["port"] != previous_port:
            self._show_settings(
                f"配置和字段设置已保存。新端口 {config['port']} 会在重启服务后生效，并且需要重新生成并替换浏览器书签。",
                "ok",
            )
            return
        self._show_settings("配置和字段设置已保存，立即生效", "ok")

    def _save_and_init_settings(self):
        previous_port = CONFIGURED_PORT
        ok, message, config = self._build_config_from_params(self._read_form_params())
        if not ok:
            self._respond(200, {"ok": False, "msg": message})
            return

        apply_config(config)
        save_config(config)
        init_ok, init_msg = init_database_schema(config["field_mappings"])
        print(f"\n[按当前设置初始化] {'OK' if init_ok else 'FAIL'}: {init_msg}", flush=True)
        if init_ok and config["port"] != previous_port:
            init_msg = (
                f"{init_msg} 新端口 {config['port']} 会在重启服务后生效，并且需要重新生成并替换浏览器书签。"
            )
        self._respond(200, {"ok": init_ok, "msg": init_msg})

    def _notice_html(self, message, kind):
        if not message:
            return ""
        safe_kind = "ok" if kind == "ok" else "err"
        return f'<div class="msg {safe_kind}">{html.escape(message)}</div>'

    def _serve_cached_image(self, raw_name):
        file_name = urllib.parse.unquote(raw_name or "")
        if not re.fullmatch(r"[0-9a-f]{40}\.[a-z0-9]+", file_name or ""):
            self.send_error(404)
            return
        file_path = os.path.join(IMAGE_CACHE_DIR, file_name)
        if not os.path.exists(file_path):
            self.send_error(404)
            return
        with open(file_path, "rb") as f:
            body = f.read()
        content_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=31536000")
        self.end_headers()
        self.wfile.write(body)

    def _auto_close_html(self, bg, msg):
        return AUTO_CLOSE_HTML.replace("__BG__", bg).replace("__MSG__", html.escape(msg))

    def _html(self, code, body):
        payload = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def _respond(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


def create_server(host="127.0.0.1", port=None):
    global ACTIVE_PORT
    bind_port = CONFIGURED_PORT if port is None else int(port)
    server = ThreadingHTTPServer((host, bind_port), Handler)
    server.timeout = 30
    ACTIVE_PORT = bind_port
    return server


def format_port_in_use_message(port, host="127.0.0.1"):
    return (
        f"端口 {port} 已被占用，无法启动本地服务。\n"
        f"请先关闭占用 http://{host}:{port} 的旧进程。\n"
        "如果这个端口对应的是你之前启动的 Image -> Notion 服务，也可以先用旧实例的设置页改成其他空闲端口，再重启服务。\n"
        "端口修改后，需要重新运行 gen_bookmark.py 生成新的 bookmark_url.txt，并替换浏览器书签。"
    )


if __name__ == "__main__":
    host = "127.0.0.1"
    try:
        server = create_server(host)
    except OSError as exc:
        err_no = getattr(exc, "errno", None)
        win_error = getattr(exc, "winerror", None)
        if err_no in (98, 10048) or win_error == 10048:
            print(format_port_in_use_message(CONFIGURED_PORT, host), flush=True)
        else:
            print(f"启动服务失败：{exc}", flush=True)
        raise SystemExit(1)
    print(f"Image -> Notion 服务已启动，监听 http://{host}:{ACTIVE_PORT}", flush=True)
    print(f"配置页面: http://{host}:{ACTIVE_PORT}/settings", flush=True)
    if not is_configured():
        print("首次使用请先打开配置页面，填写 Token、数据库 URL/ID，并设置字段后初始化表头", flush=True)
    print("按 Ctrl+C 停止\n", flush=True)
    server.serve_forever()
