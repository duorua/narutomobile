from maa.agent.agent_server import AgentServer

from .duel_guard import register
from .vision import BASE

register(AgentServer, BASE)
