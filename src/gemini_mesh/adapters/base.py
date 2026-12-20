from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum

class ReadyStatus(Enum):
    READY = "ready"
    BUSY_GENERATING = "busy_generating"
    BUSY_MCP_PENDING = "busy_mcp_pending"
    BUSY_INPUT_NOT_EMPTY = "busy_input_not_empty"
    SESSION_OFFLINE = "session_offline"
    INSTANCE_OFFLINE = "instance_offline"
    AUTH_REQUIRED = "auth_required"
    SESSION_UNRESPONSIVE = "session_unresponsive"
    ERROR = "error"

@dataclass
class DeliveryResult:
    ok: bool
    status: ReadyStatus
    detail: str = ""

class BaseAgentAdapter(ABC):
    @abstractmethod
    async def check_ready(self, agent_id: str) -> ReadyStatus: ...

    @abstractmethod
    async def deliver(self, agent_id: str, payload_text: str) -> DeliveryResult: ...

