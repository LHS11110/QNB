"""MCP (Model Context Protocol) JSON-RPC 2.0 server and stdio CLI bridge for QNB staged workspaces."""

import base64
import json
import os
import queue
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

from . import agentlink, catagents, channels, collab, editorctx, reviews, runtime, verification
from .runtime import RequestError

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
PROTOCOL_VERSION = "2025-03-26"
MCP_SESSION_IDLE_SECONDS = int(os.environ.get("QNB_MCP_IDLE_SECONDS", "180"))

SERVER_INSTRUCTIONS = (
    "QNB 상시 대기 MCP 서버입니다. 모든 파일 편집은 백엔드 스테이징 영역에서 "
    "Yjs CRDT로 병합되어 연결된 브라우저 협업자에게 즉시 브로드캐스팅되며, "
    "스테이징 파일을 점유한 활성 사용자(브라우저/MCP)가 0명이 되면 자동으로 VM 디스크에 저장 후 스테이징에서 내립니다. "
    "qnb_editor_context로 이 토큰 사용자가 IDE에서 지금 보고 있는 파일 · 커서 줄 · 드래그한 선택 영역 · 화면에 보이는 코드 · "
    "열린 파일 목록을 실시간으로 읽을 수 있고, qnb://editor/context 리소스를 구독하면 바뀔 때마다 알림을 받습니다. "
    "qnb_editor_events는 파일 열기/닫기/전환 · 커서 이동 · 드래그 선택 · 스크롤 이벤트 기록을 순서대로 돌려주고(롱 폴링 가능), "
    "qnb_capture_screen은 사용자의 브라우저에 현재 화면 캡처를 요청해 이미지로 돌려줍니다. 이 정보는 모두 "
    "브라우저와 서버 사이의 종단 암호화 WebSocket(ECDH P-256 + AES-256-GCM)으로만 전달됩니다. "
    "함수 검증은 함수 하나와 Lean 정리 하나를 1대1로 연결하며, 그 정리가 sorry 없이 Lean 검사를 통과해야 완료됩니다."
)

EDITOR_TOOLS = [
    {"name": "qnb_review_claim", "description": "IDE 검토 대기열에서 현재 사용자의 요구사항 하나를 배정받거나 기존 배정을 갱신합니다. paused이면 사람이 검토할 때까지 기다리세요.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "qnb_review_step", "description": "배정된 작업에서 현재 세부 단계의 실제 수행 결과를 기록하고 다음 단계를 받습니다.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "integer"}, "position": {"type": "integer"},
                     "result": {"type": "string"}}, "required": ["id", "position", "result"]}},
    {"name": "qnb_review_submit", "description": "배정된 파일의 작업을 제출합니다. 서버가 지정된 Lean 정리를 검사하고 변경 전후를 비교해 사람의 검토를 요청합니다.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}},
    {
        "name": "qnb_editor_context",
        "description": "이 MCP 토큰의 사용자가 IDE에서 지금 보고 있는 것을 반환합니다: 열린 파일 경로와 이름, 언어, 커서 위치와 그 줄의 "
                       "코드, 드래그로 선택한 영역(위치와 텍스트), 화면에 보이는 줄 범위와 코드, 열린 파일 목록, 다중 열 편집기의 "
                       "파일들. 브라우저 탭이 여러 개면 가장 최근에 포커스된 탭이 active입니다. 사용자마다 따로 관리됩니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_visible": {"type": "boolean", "default": True, "description": "화면에 보이는 코드 포함"},
                "include_selection": {"type": "boolean", "default": True, "description": "선택 영역 텍스트 포함"},
                "include_file": {"type": "boolean", "default": False, "description": "열린 파일 전체 내용도 포함"},
                "session_id": {"type": "string", "description": "특정 브라우저 탭(sessions[].sessionId)의 컨텍스트"},
            },
        },
    },
    {
        "name": "qnb_editor_wait_for_change",
        "description": "사용자의 편집기 컨텍스트(파일 · 커서 · 선택 · 스크롤)가 since_version 이후로 바뀔 때까지 기다렸다가 새 컨텍스트를 "
                       "반환합니다(롱 폴링, 최대 30초). 알림을 받을 수 없는 클라이언트에서 실시간으로 따라가는 데 씁니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "since_version": {"type": "integer", "minimum": 0, "description": "이전 응답의 version"},
                "timeout_seconds": {"type": "number", "minimum": 0, "maximum": 30, "default": 25},
            },
            "required": ["since_version"],
        },
    },
    {
        "name": "qnb_editor_events",
        "description": "사용자 IDE의 상호작용 이벤트 기록을 순서대로 반환합니다: file_open, file_close, file_focus(탭 전환), "
                       "cursor(커서 이동), selection(드래그로 선택한 영역과 텍스트, 선택 해제는 empty=true), scroll(보이는 줄 범위), "
                       "window_focus / window_blur / visibility, view(편집기/그래프/다중 열 전환), link_open / link_close(탭 연결), "
                       "capture_request / capture_result. since_seq 이후 것만 받고, wait_seconds를 주면 새 이벤트가 올 때까지 기다립니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "since_seq": {"type": "integer", "minimum": 0, "default": 0, "description": "이전 응답의 latestSeq"},
                "kinds": {"type": "array", "items": {"type": "string"}, "description": "이 종류의 이벤트만"},
                "path": {"type": "string", "description": "이 파일의 이벤트만"},
                "session_id": {"type": "string", "description": "특정 브라우저 탭의 이벤트만"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
                "wait_seconds": {"type": "number", "minimum": 0, "maximum": 30, "default": 0,
                                 "description": "조건에 맞는 새 이벤트가 없으면 이만큼 기다림(롱 폴링)"},
            },
        },
    },
    {
        "name": "qnb_capture_screen",
        "description": "이 MCP 토큰 사용자의 브라우저 탭에 지금 화면을 캡처해 달라고 요청하고 그 이미지를 반환합니다. 요청은 "
                       "암호화된 링크로 전달되며, 사용자가 '항상 허용'하지 않았다면 브라우저에 허용 여부를 묻는 알림이 뜹니다(거부·시간 "
                       "초과 시 오류). area를 생략(auto)하면 사용자 설정을 따릅니다: '영역 선택'이면 사용자가 보낼 부분을 드래그하고, "
                       "'전체 화면'이면 화면 전체를 보냅니다. area에 패널 이름을 주거나 rect로 좌표를 주면 그 부분만 캡처합니다. "
                       "결과의 region이 실제로 캡처한 부분입니다. 화면 캡처는 사용자에게 표시됩니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "캡처할 브라우저 탭 (생략하면 가장 최근에 포커스된 탭)"},
                "area": {"type": "string", "enum": list(agentlink.CAPTURE_AREAS), "default": "auto",
                         "description": "auto: 사용자 설정(영역 선택 또는 전체), full: 화면 전체, editor/sidebar/visualizer/terminal: 그 패널만"},
                "rect": {"type": "object", "description": "이 부분만 캡처 (브라우저 화면 CSS 픽셀, area보다 우선)",
                         "properties": {"x": {"type": "number"}, "y": {"type": "number"},
                                        "width": {"type": "number"}, "height": {"type": "number"}},
                         "required": ["x", "y", "width", "height"]},
                "format": {"type": "string", "enum": ["jpeg", "png", "webp"], "default": "jpeg"},
                "max_width": {"type": "integer", "minimum": 320, "maximum": 2560, "default": 1280},
                "quality": {"type": "number", "minimum": 0.3, "maximum": 1, "default": 0.8},
                "timeout_seconds": {"type": "number", "minimum": 3, "maximum": 60, "default": 30},
            },
        },
    },
    {
        "name": "qnb_function_verifications",
        "description": "파일의 함수마다 Lean 검증 상태를 반환합니다: verified(대응 Lean 정리가 통과, IDE에 초록 체크), "
                       "unbound(연결된 정리 없음), failed(검사 실패), stale-code(검증 후 함수가 바뀜), stale-lean(Lean 파일이 바뀌어 "
                       "다시 검사 중), missing-lean.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "소스 파일 (생략하면 사용자가 보고 있는 파일)"}},
        },
    },
    {
        "name": "qnb_verify_function",
        "description": "함수 하나를 Lean 정리 하나와 1대1로 연결하고 즉시 Lean으로 검사합니다. 정리가 sorry나 허용되지 않은 공리 없이 "
                       "통과해야 검증 완료가 되며, 이미 다른 함수에 연결된 정리는 쓸 수 없습니다. 함수나 Lean 파일이 바뀌면 다시 "
                       "검사해야 합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "함수가 있는 소스 파일"},
                "function": {"type": "string", "description": "함수 이름 또는 qnb_function_verifications의 key"},
                "lean_path": {"type": "string", "description": "정리가 들어 있는 .lean 파일"},
                "lean_decl": {"type": "string", "description": "정리 이름 (네임스페이스 포함 가능)"},
            },
            "required": ["path", "function", "lean_path", "lean_decl"],
        },
    },
    {
        "name": "qnb_unbind_function_verification",
        "description": "함수와 Lean 정리의 연결을 해제합니다(체크 표시가 사라지고 그 정리를 다른 함수에 연결할 수 있게 됩니다).",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "function": {"type": "string"}},
            "required": ["path", "function"],
        },
    },
]

RESOURCES = [{
    "uri": editorctx.RESOURCE_URI,
    "name": "editor-context",
    "title": "현재 편집기 컨텍스트",
    "description": "사용자가 IDE에서 보고 있는 파일 · 커서 · 선택 영역 · 보이는 코드 (구독하면 바뀔 때마다 notifications/resources/updated)",
    "mimeType": "application/json",
}]

TOOLS = [
    {
        "name": "qnb_workspace_status",
        "description": "현재 워크스페이스의 접속 중인 사용자와 백엔드 스테이징 영역에 올라온 파일 목록을 조회합니다.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "qnb_list_files",
        "description": "워크스페이스 디렉터리의 파일 및 폴더 목록을 조회하고 각 파일의 스테이징/미저장 상태를 함께 반환합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "조회할 절대 경로 (기본값: '/')", "default": "/"},
                "cursor": {"type": "integer", "minimum": 0, "default": 0},
            },
        },
    },
    {
        "name": "qnb_open_staged_file",
        "description": "파일을 백엔드 스테이징 영역으로 열어 현재 MCP 세션을 작업자로 등록하고 최신 내용을 반환합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "절대 파일 경로 (예: '/main.lean')"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "qnb_read_staged_file",
        "description": "스테이징 영역의 최신 파일 내용을 읽습니다. 미스테이징 상태면 디스크에서 불러온 뒤, 다른 작업자가 0명이고 keep_staged=false면 즉시 언스테이징합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "절대 파일 경로"},
                "keep_staged": {"type": "boolean", "description": "읽은 뒤에도 MCP 작업 세션을 유지할지 여부", "default": False},
            },
            "required": ["path"],
        },
    },
    {
        "name": "qnb_edit_staged_file",
        "description": "백엔드 스테이징 영역의 파일을 Yjs CRDT로 편집합니다. 연결된 다른 사용자에게 실시간 브로드캐스팅되며, 작업 중인 사용자가 0명이면 자동으로 파일시스템에 저장 후 스테이징에서 내립니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "절대 파일 경로"},
                "text": {"type": "string", "description": "전체 파일 본문을 대체할 새 텍스트 (old_text/new_text와 택1)"},
                "old_text": {"type": "string", "description": "부분 치환할 기존 텍스트"},
                "new_text": {"type": "string", "description": "부분 치환 후 새 텍스트"},
                "replace_all": {"type": "boolean", "default": False},
                "keep_staged": {"type": "boolean", "description": "편집 후에도 MCP 작업 세션을 유지할지 여부", "default": False},
            },
            "required": ["path"],
        },
    },
    {
        "name": "qnb_save_staged_file",
        "description": "스테이징 영역의 변경 내용을 VM 파일시스템에 명시적으로 저장합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "절대 파일 경로"}},
            "required": ["path"],
        },
    },
    {
        "name": "qnb_close_staged_file",
        "description": "해당 파일에서 MCP 작업 세션을 해제합니다. 남은 작업자가 0명이면 변경 사항을 자동 저장하고 스테이징에서 내립니다.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "절대 파일 경로"}},
            "required": ["path"],
        },
    },
    {
        "name": "qnb_create_file",
        "description": "VM 파일시스템에 새 파일을 생성하고 모든 협업자에게 브로드캐스팅합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "새 파일의 절대 경로"},
                "text": {"type": "string", "default": ""},
            },
            "required": ["path"],
        },
    },
    {
        "name": "qnb_mkdir",
        "description": "VM 파일시스템에 새 폴더를 생성하고 모든 협업자에게 브로드캐스팅합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "새 폴더의 절대 경로"}},
            "required": ["path"],
        },
    },
    {
        "name": "qnb_rename_entry",
        "description": "파일이나 폴더의 이름을 바꾸거나 이동하고 스테이징 영역과 모든 협업자에게 반영합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "원본 절대 경로"},
                "target": {"type": "string", "description": "새 절대 경로"},
            },
            "required": ["path", "target"],
        },
    },
    {
        "name": "qnb_delete_entry",
        "description": "파일 또는 폴더를 삭제하고 스테이징 영역과 모든 협업자에게 반영합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "삭제할 절대 경로"},
                "recursive": {"type": "boolean", "default": True},
            },
            "required": ["path"],
        },
    },
    {
        "name": "qnb_compile_agent_workflow",
        "description": "범주론 기반 멀티-에이전트 워크플로우(Traced Symmetric Monoidal Wiring Diagram / Lens / Pullback / Coproduct)를 정적 타입 및 법칙 검증하고 2D 배선 레이아웃을 생성합니다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "spec": {"type": "object", "description": "워크플로우 root 및 노드/조합자 정의 JSON 객체"},
            },
            "required": ["spec"],
        },
    },
]


def _text_result(payload, *, is_error=False):
    extra = payload.pop("_content", []) if isinstance(payload, dict) else []
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str) if not isinstance(payload, str) else payload
    return {"content": [{"type": "text", "text": text}] + extra, "isError": is_error}


def _call_tool(name, args, workspace, actor, mcp_session_id):
    args = args if isinstance(args, dict) else {}
    owner_id = workspace["owner_id"]
    vm_id = workspace["vm_id"]

    if name in ("qnb_review_claim", "qnb_review_step", "qnb_review_submit"):
        scope = (owner_id, actor["accountId"])
        if name == "qnb_review_claim":
            return reviews.claim(scope, mcp_session_id)
        if name == "qnb_review_step":
            return reviews.finish_step(scope, mcp_session_id, args)
        return reviews.submit(scope, mcp_session_id, args.get("id"), workspace, _reader(workspace))

    if name == "qnb_workspace_status":
        status = collab.staging.list_staged(owner_id)
        return {
            "workspace": {
                "ownerId": owner_id,
                "ownerEmail": workspace["owner_email"],
                "shared": workspace["shared"],
            },
            **status,
        }

    if name == "qnb_list_files":
        dir_path = runtime.path(args.get("path", "/"))
        cursor = args.get("cursor", 0)
        listed = runtime.workspace(vm_id, "list", dir_path, cursor=cursor)
        staged_map = {item["path"]: item for item in collab.staging.list_staged(owner_id)["stagedFiles"]}
        prefix = "" if dir_path == "/" else dir_path
        enriched = []
        for entry_name, entry_type in listed.get("entries", []):
            full_path = f"{prefix}/{entry_name}"
            stage_info = staged_map.get(full_path)
            enriched.append({
                "name": entry_name,
                "path": full_path,
                "type": entry_type,
                "staged": stage_info is not None,
                "dirty": stage_info["dirty"] if stage_info else False,
                "activeUsers": stage_info["activeCount"] if stage_info else 0,
            })
        return {"path": dir_path, "entries": enriched, "cursor": listed.get("cursor")}

    if name == "qnb_open_staged_file":
        return collab.staging.open_file(workspace, args.get("path"), mcp_session_id, actor, attach=True)

    if name == "qnb_read_staged_file":
        file_path = args.get("path")
        keep = bool(args.get("keep_staged", False))
        opened = collab.staging.open_file(workspace, file_path, mcp_session_id, actor, attach=keep)
        if not keep and opened["activeCount"] == 0:
            collab.staging.close_file(workspace, file_path, mcp_session_id, actor)
        return opened

    if name == "qnb_edit_staged_file":
        file_path = runtime.path(args.get("path"))
        keep = bool(args.get("keep_staged", False))
        full_text = args.get("text")
        old_text = args.get("old_text")
        new_text = args.get("new_text")
        if full_text is not None:
            target_text = full_text
        elif isinstance(old_text, str) and isinstance(new_text, str):
            current = collab.staging.open_file(workspace, file_path, mcp_session_id, actor, attach=keep)
            src = current["text"]
            count = src.count(old_text)
            if count == 0:
                if not keep and current["activeCount"] == 0:
                    collab.staging.close_file(workspace, file_path, mcp_session_id, actor)
                raise RequestError("치환할 old_text를 파일에서 찾지 못했습니다.", 409)
            if args.get("replace_all"):
                target_text = src.replace(old_text, new_text)
            else:
                if count > 1:
                    if not keep and current["activeCount"] == 0:
                        collab.staging.close_file(workspace, file_path, mcp_session_id, actor)
                    raise RequestError(f"old_text가 {count}곳에서 발견되었습니다. 더 구체적으로 지정하거나 replace_all=true를 사용하세요.", 409)
                target_text = src.replace(old_text, new_text, 1)
        else:
            raise RequestError("text 또는 (old_text, new_text)를 모두 제공해야 합니다.")

        if keep:
            collab.staging.open_file(workspace, file_path, mcp_session_id, actor, attach=True)
        return collab.staging.edit_file(
            workspace, file_path, mcp_session_id, actor,
            new_text=target_text,
            auto_unstage_if_zero=not keep,
            include_text=True,
        )

    if name == "qnb_save_staged_file":
        return collab.staging.save_file(workspace, args.get("path"), actor)

    if name == "qnb_close_staged_file":
        return collab.staging.close_file(workspace, args.get("path"), mcp_session_id, actor)

    if name == "qnb_create_file":
        return collab.staging.mutate_fs(
            workspace, actor, "write", args.get("path"),
            text=args.get("text", ""), create=True,
        )

    if name == "qnb_mkdir":
        return collab.staging.mutate_fs(workspace, actor, "mkdir", args.get("path"))

    if name == "qnb_rename_entry":
        return collab.staging.mutate_fs(
            workspace, actor, "rename", args.get("path"),
            target=args.get("target"),
        )

    if name == "qnb_delete_entry":
        return collab.staging.mutate_fs(
            workspace, actor, "delete", args.get("path"),
            recursive=args.get("recursive", True),
        )

    if name in EDITOR_TOOL_NAMES:
        return _call_editor_tool(name, args, workspace, actor)

    if name == "qnb_compile_agent_workflow":
        spec = args.get("spec")
        if not isinstance(spec, dict):
            raise RequestError("검증할 `spec` 객체가 필요합니다.")
        return catagents.compile_workflow_json(spec)

    raise RequestError(f"알 수 없는 MCP 도구입니다: {name}", 404)


def _reader(workspace):
    owner_id, vm_id = workspace["owner_id"], workspace["vm_id"]
    return lambda path: collab.staging.read_effective_text(owner_id, vm_id, runtime.path(path))


def _verification_changed(owner_id, path):
    channels.manager._broadcast(owner_id, {"type": "verification", "path": path})


def _editor_snapshot(workspace, actor, *, include_visible=True, include_selection=True, include_file=False,
                     session_id=None):
    account_id = actor.get("accountId")
    snap = editorctx.hub.snapshot(account_id, session_id=session_id, include_visible=include_visible,
                                  include_selection=include_selection)
    active = snap["active"]
    if active:
        active["sameWorkspace"] = active.get("workspaceOwnerId") == workspace["owner_id"]
        if include_file and active.get("path"):
            if active["sameWorkspace"]:
                try:
                    active["fileText"] = _reader(workspace)(active["path"])
                except RequestError as err:
                    active["fileTextError"] = str(err)
            else:
                active["fileTextError"] = "사용자가 이 MCP 토큰과 다른 워크스페이스의 파일을 보고 있습니다."
    links = agentlink.hub.links(account_id)
    snap["link"] = {
        "protocol": agentlink.PROTOCOL,
        "encryption": "ECDH P-256 + HKDF-SHA256 + AES-256-GCM",
        "latestEventSeq": agentlink.hub.latest_seq(account_id),
        "tabs": [{"sessionId": l["sessionId"], "openFiles": l["openFiles"], "activePath": l["activePath"],
                  "capture": l["capture"], "captureScope": l["captureScope"], "workspaceOwnerId": l["workspaceOwnerId"],
                  "connectedAt": round(l["connectedAt"], 3)} for l in links],
    }
    if not snap["connected"]:
        snap["hint"] = "이 사용자의 IDE가 열려 있지 않습니다. 브라우저에서 QNB IDE를 열면 실시간으로 공유됩니다."
    return snap


def _number(value, default, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return min(high, max(low, value))


def _editor_events(args, actor):
    account_id = actor.get("accountId")
    since = args.get("since_seq", 0)
    if isinstance(since, bool) or not isinstance(since, int) or since < 0:
        raise RequestError("since_seq는 0 이상의 정수여야 합니다.")
    kinds = args.get("kinds")
    if kinds is not None and (not isinstance(kinds, list) or not all(isinstance(k, str) for k in kinds)):
        raise RequestError("kinds는 문자열 배열이어야 합니다.")
    kinds = set(kinds or ()) or None
    path = runtime.path(args["path"]) if args.get("path") else None
    session_id = args.get("session_id") or None
    limit = int(_number(args.get("limit"), 100, 1, 500))
    wait = _number(args.get("wait_seconds"), 0.0, 0.0, 30.0)
    if wait > 0:
        agentlink.hub.wait_events(account_id, since, wait, lambda e: (
            (not kinds or e["kind"] in kinds) and (not path or e.get("path") == path)
            and (not session_id or e["sessionId"] == session_id)))
    result = agentlink.hub.events(account_id, since=since, kinds=kinds, path=path, session_id=session_id, limit=limit)
    result["connectedTabs"] = len(agentlink.hub.links(account_id))
    if result["gap"]:
        result["hint"] = "since_seq 이후 일부 오래된 이벤트는 보관 한도를 넘어 사라졌습니다."
    return result


def _capture_screen(args, actor):
    fmt = args.get("format") or "jpeg"
    if fmt not in agentlink.CAPTURE_FORMATS:
        raise RequestError("format은 jpeg, png, webp 중 하나여야 합니다.")
    area = args.get("area") or "auto"
    if area not in agentlink.CAPTURE_AREAS:
        raise RequestError("area는 " + ", ".join(agentlink.CAPTURE_AREAS) + " 중 하나여야 합니다.")
    try:
        rect = agentlink.capture_rect(args.get("rect"))
    except ValueError as err:
        raise RequestError(str(err)) from None
    result = agentlink.hub.request_capture(
        actor.get("accountId"), session_id=args.get("session_id") or None, fmt=fmt,
        max_width=int(_number(args.get("max_width"), 1280, 320, 2560)),
        quality=float(_number(args.get("quality"), 0.8, 0.3, 1.0)), area=area, rect=rect,
        timeout=float(_number(args.get("timeout_seconds"), 30.0, 3.0, 60.0)))
    if not result.get("ok"):
        return result
    image = result.pop("image")
    result["_content"] = [{"type": "image", "data": base64.b64encode(image).decode("ascii"), "mimeType": result["mime"]}]
    return result


def _target_path(args, workspace, actor):
    path = args.get("path")
    if path:
        return runtime.path(path)
    active = editorctx.hub.snapshot(actor.get("accountId"), include_visible=False, include_selection=False)["active"]
    if not active or not active.get("path"):
        raise RequestError("path를 지정하거나 IDE에서 파일을 여세요.")
    return runtime.path(active["path"])


def _call_editor_tool(name, args, workspace, actor):
    owner_id = workspace["owner_id"]
    if name == "qnb_editor_context":
        return _editor_snapshot(
            workspace, actor, include_visible=args.get("include_visible", True) is not False,
            include_selection=args.get("include_selection", True) is not False,
            include_file=bool(args.get("include_file")), session_id=args.get("session_id") or None)
    if name == "qnb_editor_wait_for_change":
        since = args.get("since_version")
        if isinstance(since, bool) or not isinstance(since, int) or since < 0:
            raise RequestError("since_version은 0 이상의 정수여야 합니다.")
        timeout = args.get("timeout_seconds", 25)
        timeout = 25.0 if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) else min(30.0, max(0.0, timeout))
        version = editorctx.hub.wait(actor.get("accountId"), since, timeout)
        snap = _editor_snapshot(workspace, actor)
        snap["changed"] = version > since
        return snap
    if name == "qnb_editor_events":
        return _editor_events(args, actor)
    if name == "qnb_capture_screen":
        return _capture_screen(args, actor)
    if name == "qnb_function_verifications":
        path = _target_path(args, workspace, actor)
        reader = _reader(workspace)
        recheck = lambda row, text: verification.schedule_recheck(
            owner_id, workspace["vm_id"], row, text, lambda p: _verification_changed(owner_id, p))
        return verification.status(owner_id, path, reader(path), None, reader, recheck=recheck)
    if name == "qnb_verify_function":
        result = verification.verify(owner_id, workspace["vm_id"], actor.get("accountId"), args.get("path"),
                                     args.get("function"), args.get("lean_path"), args.get("lean_decl"),
                                     _reader(workspace))
        _verification_changed(owner_id, runtime.path(args.get("path")))
        return result
    if name == "qnb_unbind_function_verification":
        result = verification.unbind(owner_id, args.get("path"), args.get("function"))
        _verification_changed(owner_id, runtime.path(args.get("path")))
        return result
    raise RequestError(f"알 수 없는 MCP 도구입니다: {name}", 404)


class McpSessionHub:
    """Always-on in-process registry for remote MCP Streamable HTTP & SSE sessions."""

    def __init__(self, idle_seconds=MCP_SESSION_IDLE_SECONDS):
        self.idle_seconds = idle_seconds
        self._lock = threading.Lock()
        self._sessions = {}
        self._reaper_started = False

    def _ensure_reaper_locked(self):
        if self._reaper_started:
            return
        self._reaper_started = True

        def _loop():
            while True:
                time.sleep(15.0)
                try:
                    self.reap_expired()
                except Exception:
                    pass

        t = threading.Thread(target=_loop, name="qnb-mcp-reaper", daemon=True)
        t.start()

    def active_count(self):
        with self._lock:
            return len(self._sessions)

    def ensure_session(self, session_id, workspace, actor, *, sse_owned=False):
        now = time.monotonic()
        with self._lock:
            self._ensure_reaper_locked()
            entry = self._sessions.get(session_id)
            if entry is not None:
                entry["last_seen"] = now
                if sse_owned:
                    entry["sse_owned"] = True
                return session_id
            self._sessions[session_id] = {
                "session_id": session_id,
                "owner_id": workspace["owner_id"],
                "account_id": actor.get("accountId"),
                "actor": actor,
                "created_at": now,
                "last_seen": now,
                "sse_queues": set(),
                "sse_owned": bool(sse_owned),
                "subscriptions": set(),
            }
        collab.staging.register_client(workspace["owner_id"], session_id, actor)
        return session_id

    def attach_sse(self, session_id, workspace, actor, *, sse_owned=False):
        self.ensure_session(session_id, workspace, actor, sse_owned=sse_owned)
        q = queue.Queue(maxsize=256)
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is None:
                self._sessions[session_id] = {
                    "session_id": session_id,
                    "owner_id": workspace["owner_id"],
                    "account_id": actor.get("accountId"),
                    "actor": actor,
                    "created_at": time.monotonic(),
                    "last_seen": time.monotonic(),
                    "sse_queues": {q},
                    "sse_owned": bool(sse_owned),
                    "subscriptions": set(),
                }
            else:
                entry["sse_queues"].add(q)
                entry["last_seen"] = time.monotonic()
        return q

    def push_sse_message(self, session_id, message):
        with self._lock:
            entry = self._sessions.get(session_id)
            if not entry:
                return False
            entry["last_seen"] = time.monotonic()
            queues = list(entry["sse_queues"])
        if not queues:
            return False
        for q in queues:
            try:
                q.put_nowait(message)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(message)
                except queue.Full:
                    pass
        return True

    def detach_sse(self, session_id, q):
        should_close = False
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry:
                entry["sse_queues"].discard(q)
                entry["last_seen"] = time.monotonic()
                if entry["sse_owned"] and not entry["sse_queues"]:
                    should_close = True
        if should_close:
            self.close_session(session_id)

    def close_session(self, session_id):
        with self._lock:
            entry = self._sessions.pop(session_id, None)
            if not entry:
                return {"released": True, "sessionId": session_id, "events": []}
            queues = list(entry["sse_queues"])
            owner_id = entry["owner_id"]
        for q in queues:
            try:
                q.put_nowait(None)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(None)
                except (queue.Empty, queue.Full):
                    pass
        events = collab.staging.unregister_client(owner_id, session_id)
        return {"released": True, "sessionId": session_id, "events": events}

    def set_subscription(self, session_id, uri, on):
        with self._lock:
            entry = self._sessions.get(session_id)
            if entry is None:
                return False
            subs = entry.setdefault("subscriptions", set())
            (subs.add if on else subs.discard)(uri)
            return True

    def notify_account(self, account_id, uri):
        """Send notifications/resources/updated to this account's sessions subscribed to ``uri``."""
        with self._lock:
            targets = [sid for sid, e in self._sessions.items()
                       if e.get("account_id") == account_id and uri in e.get("subscriptions", ()) and e["sse_queues"]]
        message = {"jsonrpc": "2.0", "method": "notifications/resources/updated", "params": {"uri": uri}}
        for sid in targets:
            self.push_sse_message(sid, message)
        return len(targets)

    def reap_expired(self, now=None):
        current = time.monotonic() if now is None else now
        expired = []
        with self._lock:
            for sid, entry in self._sessions.items():
                if not entry["sse_queues"] and (current - entry["last_seen"]) > self.idle_seconds:
                    expired.append(sid)
        for sid in expired:
            self.close_session(sid)
        return expired


hub = McpSessionHub()
EDITOR_TOOL_NAMES = {tool["name"] for tool in EDITOR_TOOLS}
TOOLS = TOOLS + EDITOR_TOOLS
editorctx.hub.add_listener(lambda account_id, version: hub.notify_account(account_id, editorctx.RESOURCE_URI))


def handle_jsonrpc(req, workspace, actor, *, mcp_session_id):
    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}, 400

    req_id = req.get("id")
    is_notification = "id" not in req
    method = req.get("method")
    params = req.get("params") or {}

    if method == "notifications/initialized" or method == "notifications/cancelled":
        return None, 202

    if is_notification:
        # Handle side effects if any, then return HTTP 202 with no JSON-RPC response body.
        if method == "qnb/releaseSession":
            hub.close_session(mcp_session_id)
        return None, 202

    if method == "initialize":
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        negotiated = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {"listChanged": False},
                                 "resources": {"subscribe": True, "listChanged": False}},
                "serverInfo": {"name": "qnb-mcp", "version": "1.3.0"},
                "instructions": SERVER_INSTRUCTIONS,
            },
        }, 200

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}, 200

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}, 200

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": RESOURCES}}, 200

    if method == "resources/templates/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": []}}, 200

    if method == "resources/read":
        uri = params.get("uri") if isinstance(params, dict) else None
        if uri != editorctx.RESOURCE_URI:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32002, "message": f"Resource not found: {uri}"}}, 200
        snap = _editor_snapshot(workspace, actor)
        return {"jsonrpc": "2.0", "id": req_id, "result": {"contents": [{
            "uri": uri, "mimeType": "application/json", "text": json.dumps(snap, ensure_ascii=False, indent=2),
        }]}}, 200

    if method in ("resources/subscribe", "resources/unsubscribe"):
        uri = params.get("uri") if isinstance(params, dict) else None
        if uri != editorctx.RESOURCE_URI:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32002, "message": f"Resource not found: {uri}"}}, 200
        hub.set_subscription(mcp_session_id, uri, method == "resources/subscribe")
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}, 200

    if method == "tools/call":
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        try:
            res = _call_tool(tool_name, arguments, workspace, actor, mcp_session_id)
            failed = isinstance(res, dict) and res.get("ok") is False
            return {"jsonrpc": "2.0", "id": req_id, "result": _text_result(res, is_error=failed)}, 200
        except RequestError as err:
            return {"jsonrpc": "2.0", "id": req_id, "result": _text_result(str(err), is_error=True)}, 200

    if method == "qnb/releaseSession":
        res = hub.close_session(mcp_session_id)
        return {"jsonrpc": "2.0", "id": req_id, "result": res}, 200

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }, 200


def handle_jsonrpc_payload(payload, workspace, actor, *, mcp_session_id):
    if isinstance(payload, list):
        if not payload:
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}, 400
        responses = []
        for item in payload:
            resp, _ = handle_jsonrpc(item, workspace, actor, mcp_session_id=mcp_session_id)
            if resp is not None:
                responses.append(resp)
        if not responses:
            return None, 202
        return responses, 200
    if isinstance(payload, dict):
        return handle_jsonrpc(payload, workspace, actor, mcp_session_id=mcp_session_id)
    return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}, 400


def _post_remote(url, token, session_id, workspace_owner, payload):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {token}",
        "Mcp-Session-Id": session_id,
        "X-QNB-MCP-Session": session_id,
    }
    if workspace_owner:
        headers["X-QNB-Workspace-Owner"] = str(workspace_owner)
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=35) as resp:
            if resp.status in (202, 204):
                return None
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else None
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", errors="replace")
        return {
            "jsonrpc": "2.0",
            "id": payload.get("id") if isinstance(payload, dict) else None,
            "error": {"code": -32000, "message": f"HTTP {err.code}: {detail}"},
        }
    except (OSError, ValueError) as err:
        return {
            "jsonrpc": "2.0",
            "id": payload.get("id") if isinstance(payload, dict) else None,
            "error": {"code": -32001, "message": str(err)},
        }


def _relay_notifications(url, token, session_id, workspace_owner, write, stop):
    """Keep a GET event stream open and forward server notifications (resource updates) to stdout."""
    delay = 1.0
    while not stop.is_set():
        headers = {"Accept": "text/event-stream", "Authorization": f"Bearer {token}", "Mcp-Session-Id": session_id}
        if workspace_owner:
            headers["X-QNB-Workspace-Owner"] = str(workspace_owner)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers, method="GET"), timeout=60) as resp:
                delay = 1.0
                for raw in resp:
                    if stop.is_set():
                        return
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    if not line.startswith("data:"):
                        continue
                    try:
                        msg = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    if isinstance(msg, dict) and "method" in msg and "id" not in msg:
                        write(msg)
        except (urllib.error.URLError, OSError, ValueError):
            pass
        stop.wait(delay)
        delay = min(delay * 2, 30.0)


def main():
    base_url = os.environ.get("QNB_URL", "https://qnb.p-e.kr").rstrip("/")
    token = os.environ.get("QNB_MCP_TOKEN", "").strip()
    workspace_owner = os.environ.get("QNB_WORKSPACE_OWNER", "").strip()
    if not token:
        sys.stderr.write("QNB_MCP_TOKEN 환경변수가 필요합니다.\n")
        sys.exit(1)

    endpoint = f"{base_url}/mcp"
    session_id = "mcp-" + uuid.uuid4().hex[:12]
    out_lock = threading.Lock()
    stop = threading.Event()

    def write(obj):
        with out_lock:
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    relay = None

    try:
        for line in sys.stdin:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                msg = json.loads(stripped)
            except ValueError as err:
                out = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(err)}}
                write(out)
                continue
            response = _post_remote(endpoint, token, session_id, workspace_owner, msg)
            if response is not None and "id" in msg and msg["id"] is not None:
                write(response)
            if relay is None and isinstance(msg, dict) and msg.get("method") == "initialize":
                relay = threading.Thread(target=_relay_notifications, name="qnb-mcp-notify", daemon=True,
                                         args=(endpoint, token, session_id, workspace_owner, write, stop))
                relay.start()
    finally:
        stop.set()
        _post_remote(endpoint, token, session_id, workspace_owner, {
            "jsonrpc": "2.0",
            "id": "cleanup",
            "method": "qnb/releaseSession",
            "params": {},
        })


if __name__ == "__main__":
    main()
