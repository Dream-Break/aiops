import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decrypt_secret
from app.models.asset import Credential
from app.services.executor.base import ResolvedCredential, TargetHost, UserContext


class CredentialResolutionError(Exception):
    pass


class LocalVaultProvider:
    """AES-256-GCM local database vault provider (V1 default)."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def resolve(
        self,
        credential_ref: str,
        target: TargetHost,
        operator: UserContext,
    ) -> ResolvedCredential:
        try:
            cred_uuid = uuid.UUID(credential_ref)
        except ValueError as exc:
            raise CredentialResolutionError("无效的凭证引用 ID") from exc

        result = await self._db.execute(select(Credential).where(Credential.id == cred_uuid))
        cred = result.scalar_one_or_none()
        if cred is None:
            raise CredentialResolutionError("关联凭证不存在")

        try:
            plaintext_secret = decrypt_secret(cred.secret_ciphertext, cred.secret_nonce)
        except Exception as exc:
            raise CredentialResolutionError("凭证解密失败，请检查 VAULT_MASTER_KEY 配置") from exc

        return ResolvedCredential(
            credential_id=str(cred.id),
            auth_type=cred.auth_type,
            username=cred.username,
            secret=plaintext_secret,
        )
