"""Explicit test doubles under tests/ implementing core Protocol interfaces."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.core.auth import ClerkInvitationResult, ClerkUserProfile, VerifiedToken
from app.core.errors import AppError, ErrorCode
from app.platform.embeddings import EMBEDDING_DIMENSIONS, EmbeddingTaskType, l2_normalize
from app.platform.image_ops import MAX_UPLOAD_BYTES
from app.platform.llm import ImagePayload, LLMCallResult
from app.platform.storage import (
    DEFAULT_SIGNED_URL_TTL_SECONDS,
    ResourceType,
    StorageFolder,
    StoredObject,
)


@dataclass
class FakeTokenVerifier:
    """In-memory TokenVerifier mapping bearer token strings to VerifiedToken claims."""

    tokens: dict[str, VerifiedToken] = field(default_factory=dict)

    def register(
        self,
        token: str,
        *,
        clerk_user_id: str,
        issuer: str = "https://test.clerk.accounts.dev",
        authorized_party: str | None = "http://localhost:5173",
    ) -> None:
        self.tokens[token] = VerifiedToken(
            clerk_user_id=clerk_user_id,
            issuer=issuer,
            authorized_party=authorized_party,
        )

    async def verify(self, token: str) -> VerifiedToken:
        verified = self.tokens.get(token)
        if verified is None:
            raise AppError(code=ErrorCode.AUTH_REQUIRED, message="Invalid test token")
        return verified


@dataclass
class FakeClerkClient:
    """In-memory ClerkIdentityClient recording calls for assertions."""

    users: dict[str, ClerkUserProfile] = field(default_factory=dict)
    sent_invitations: list[dict[str, Any]] = field(default_factory=list)
    get_user_calls: list[str] = field(default_factory=list)

    def register_user(
        self,
        *,
        clerk_user_id: str,
        email: str,
        full_name: str,
        email_verified: bool = True,
    ) -> None:
        self.users[clerk_user_id] = ClerkUserProfile(
            clerk_user_id=clerk_user_id,
            email=email,
            email_verified=email_verified,
            full_name=full_name,
        )

    async def get_user_profile(self, clerk_user_id: str) -> ClerkUserProfile:
        self.get_user_calls.append(clerk_user_id)
        profile = self.users.get(clerk_user_id)
        if profile is None:
            raise AppError(code=ErrorCode.AUTH_REQUIRED, message="Test user not found in Clerk")
        return profile

    async def create_invitation(
        self,
        *,
        email: str,
        redirect_url: str,
        public_metadata: dict[str, Any],
    ) -> ClerkInvitationResult:
        inv_id = f"inv_test_{len(self.sent_invitations) + 1}"
        self.sent_invitations.append(
            {
                "id": inv_id,
                "email": email,
                "redirect_url": redirect_url,
                "public_metadata": public_metadata,
            }
        )
        return ClerkInvitationResult(invitation_id=inv_id, status="pending")


@dataclass
class FakeStorage:
    """In-memory StorageService test double (zero network, zero disk)."""

    objects: dict[str, bytes] = field(default_factory=dict)
    deleted: list[str] = field(default_factory=list)

    async def upload_bytes(
        self,
        *,
        organization_id: uuid.UUID,
        folder: StorageFolder,
        object_id: str,
        data: bytes,
        file_ext: str,
        resource_type: ResourceType = "image",
    ) -> StoredObject:
        ext = file_ext.lstrip(".")
        public_id = f"org/{organization_id}/{folder}/{object_id}"
        if resource_type == "raw" and ext:
            public_id = f"{public_id}.{ext}"
        self.objects[public_id] = data
        return StoredObject(
            public_id=public_id,
            resource_type=resource_type,
            format=ext,
            byte_size=len(data),
        )

    def get_signed_url(
        self,
        public_id: str,
        *,
        resource_type: ResourceType = "image",
        file_ext: str = "jpg",
        ttl_seconds: int = DEFAULT_SIGNED_URL_TTL_SECONDS,
        attachment: bool = False,
    ) -> str | None:
        if not public_id:
            return None
        return (
            f"https://fake-storage.test/{resource_type}/{public_id}"
            f"?ext={file_ext}&ttl={ttl_seconds}&att={int(attachment)}"
        )

    async def delete_asset(
        self,
        public_id: str,
        *,
        resource_type: ResourceType = "image",
    ) -> None:
        self.deleted.append(public_id)
        self.objects.pop(public_id, None)

    async def download_bytes(
        self,
        public_id: str,
        *,
        resource_type: ResourceType = "image",
        file_ext: str = "jpg",
        max_bytes: int = MAX_UPLOAD_BYTES,
    ) -> bytes:
        del resource_type, file_ext, max_bytes
        if public_id in self.objects:
            return self.objects[public_id]
        base = public_id.rsplit(".", 1)[0] if "." in public_id else public_id
        if base in self.objects:
            return self.objects[base]
        raise AppError(code=ErrorCode.NOT_FOUND, message="Fake stored object not found")


class FakeEmbeddingProvider:
    """Deterministic 768-d hashed bag-of-words embedding double for tests & CI evals."""

    def __init__(self, dimensions: int = EMBEDDING_DIMENSIONS) -> None:
        self._dimensions = dimensions
        self.calls: list[tuple[int, EmbeddingTaskType]] = []

    @property
    def model_name(self) -> str:
        return "fake-embedding-768"

    async def embed_texts(
        self,
        texts: list[str],
        *,
        task_type: EmbeddingTaskType = "RETRIEVAL_DOCUMENT",
    ) -> list[list[float]]:
        self.calls.append((len(texts), task_type))
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self._dimensions
            tokens = re.findall(r"[a-z0-9]+", text.lower())
            if not tokens:
                vec[0] = 1.0
            else:
                for tok in tokens:
                    digest = hashlib.sha256(tok.encode("utf-8")).digest()
                    idx = int.from_bytes(digest[:4], "big") % self._dimensions
                    sign = 1.0 if digest[4] % 2 == 0 else -1.0
                    vec[idx] += sign
            vectors.append(l2_normalize(vec))
        return vectors


@dataclass
class FakeLLMProvider:
    """Deterministic LLMProvider double for unit tests, integration tests, and CI evals."""

    observe_response: dict[str, Any] | None = None
    reason_responses: list[dict[str, Any] | Exception] = field(default_factory=list)
    chat_response: str = (
        "Please verify findings using approved site procedures and active OEM revisions."
    )
    provider_name: str = "fake"
    observer_model_name: str = "fake-vision-1"
    reasoner_model_name: str = "fake-reasoner-1"
    observe_calls: int = 0
    reason_calls: int = 0
    chat_calls: int = 0

    @property
    def name(self) -> str:
        return self.provider_name

    @property
    def observer_model(self) -> str:
        return self.observer_model_name

    @property
    def reasoner_model(self) -> str:
        return self.reasoner_model_name

    @property
    def supports_vision(self) -> bool:
        return True

    async def observe_images(
        self,
        *,
        images: list[ImagePayload],
        system_instruction: str,
        prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult:
        self.observe_calls += 1
        body = self.observe_response or {
            "observations": [
                {
                    "obs_id": f"OBS_{i}",
                    "image_label": img.label,
                    "kind": "oil_stain",
                    "location": "bearing housing exterior",
                    "description": "Visible dark oil sheen around seal gland area.",
                    "visual_severity": "moderate",
                    "ambiguous": False,
                    "box_2d": [200, 200, 600, 600],
                    "ocr_text": [],
                }
                for i, img in enumerate(images)
            ],
            "cannot_determine": ["Internal bearing race pitting cannot be confirmed from photos."],
            "untrusted_ocr_summary": [],
        }
        return LLMCallResult(
            text=json.dumps(body),
            provider=self.provider_name,
            model=self.observer_model_name,
        )

    async def reason_json(
        self,
        *,
        system_instruction: str,
        prompt: str,
        json_schema: dict[str, Any],
    ) -> LLMCallResult:
        self.reason_calls += 1
        if self.reason_responses:
            nxt = self.reason_responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return LLMCallResult(
                text=json.dumps(nxt),
                provider=self.provider_name,
                model=self.reasoner_model_name,
            )
        default_body: dict[str, Any] = {
            "summary": (
                "Possible external seal leakage or bearing distress requiring verification."
            ),
            "observed_evidence": ["Visible dark oil sheen around seal gland area (OBS_0)."],
            "reported_symptoms": ["Reported abnormal vibration/leakage."],
            "missing_information": ["Historical baseline readings and internal inspection."],
            "manual_references": [],
            "risk_level": "medium",
            "safety_warning": "Follow site isolation/LOTO and approved work permit procedures.",
            "safety_precautions": ["Isolate energy sources before inspection."],
            "possible_causes": [
                {
                    "name": "Possible mechanical seal wear",
                    "rationale": "Consistent with reported symptoms and general failure mode.",
                    "evidence_refs": ["REPORTED"],
                    "missing": ["Internal seal face inspection"],
                    "uncertainty": "plausible",
                    "verification_method": (
                        "Inspect seal housing after safe isolation and depressurization."
                    ),
                }
            ],
            "troubleshooting_steps": [
                {
                    "order": 1,
                    "activity": "Verify area safety and isolate equipment",
                    "purpose": "Ensure safe access before closer external inspection",
                    "tools": ["PPE", "LOTO locks"],
                    "observation": "Confirm zero energy and safe temperature",
                    "interpretation": "Safe to proceed only after authorized permit verification",
                    "safety_prerequisites": ["Approved permit to work", "LOTO completed"],
                }
            ],
            "corrective_actions": ["Plan qualified seal inspection if leakage persists."],
            "preventive_actions": ["Monitor trend readings over subsequent shifts."],
            "verification_requirements": ["Confirm normal operation with authorized engineer."],
            "disclaimer": "placeholder overwritten by guard",
        }
        return LLMCallResult(
            text=json.dumps(default_body),
            provider=self.provider_name,
            model=self.reasoner_model_name,
        )

    async def chat_reply(
        self,
        *,
        system_instruction: str,
        prompt: str,
    ) -> LLMCallResult:
        self.chat_calls += 1
        return LLMCallResult(
            text=self.chat_response,
            provider=self.provider_name,
            model=self.reasoner_model_name,
        )
