"""Peers: another person's agent, connected by consent of both people (docs/peers.md)."""

from nanomuse.peers.service import PeerError, PeerService
from nanomuse.peers.store import Peer, PeerStore

__all__ = ["Peer", "PeerError", "PeerService", "PeerStore"]
