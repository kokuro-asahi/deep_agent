"""Save provider output in the authenticated workspace's private COS mount."""

from contextlib import contextmanager
import hashlib
import mimetypes
from pathlib import PurePosixPath
import shlex

from app.object_storage import cos_client
from app.sandbox.delivery import artifact_url, mounted_object_key, mounted_storage


class GeneratedMediaStore:
    def __init__(self, settings, *, workspace=None):
        self.settings, self.workspace = settings, workspace
        self.bucket, self.region = mounted_storage(settings)
        # Validate configuration before calling a generation provider.
        mounted_object_key(settings, "configuration-check", "/workspace/generated/check")
        if workspace is not None:
            self.scope, self.manager = workspace.scope, workspace.manager
            self.root = workspace.directory + "/generated"
            self.skill_files = workspace.skill_files
        else:
            from langgraph.config import get_config
            from app.runtime import runtime
            from app.sandbox.backend import execution_scope, selected_skills_backend

            self.scope = execution_scope()
            self.manager = runtime.get_sandbox_manager()
            if self.manager is None:
                raise ValueError("生成结果保存需要启用当前会话沙箱")
            active = get_config().get("configurable", {}).get("subagent_scope", {}).get("active_skill_ids", [])
            _, self.skill_files = selected_skills_backend(settings, tuple(active))
            self.root = "/workspace/generated"

    @contextmanager
    def operation(self):
        if self.workspace is not None:
            # Recheck the immutable task's lease and write boundary on each use.
            with self.workspace._operation() as transport:
                yield transport.sandbox
        else:
            with self.manager.operation(self.scope, self.skill_files) as sandbox:
                yield sandbox

    def _check(self, sandbox, path, size, sha=None):
        program = ["import hashlib,pathlib", f"p=pathlib.Path({path!r})",
                   "assert p.resolve()==p, 'Symbolic links are not allowed'"]
        if sha is not None:
            program.extend([
                f"valid=p.is_file() and p.stat().st_size=={size}",
                "if valid:",
                "    h=hashlib.sha256()",
                "    with p.open('rb') as f:",
                "        for chunk in iter(lambda:f.read(1024*1024),b''): h.update(chunk)",
                f"    valid=h.hexdigest()=={sha!r}",
                "print(valid)",
            ])
        result = self.manager.provider.run(sandbox, "python3 -c " + shlex.quote("\n".join(program)), timeout=60)
        if result.exit_code:
            raise ValueError("生成文件目录不可用或包含符号链接")
        return sha is None or result.stdout.strip() == "True"

    def upload(self, local_file, relative_path):
        relative = PurePosixPath(relative_path)
        if (relative.is_absolute() or str(relative) != relative_path or ".." in relative.parts
                or "\\" in relative_path or any(ord(c) < 32 for c in relative_path)
                or len(relative.parts) < 2 or relative.parts[0] not in {"images", "videos"}):
            raise ValueError("生成文件必须保存在 generated/images 或 generated/videos 目录")
        path = self.root + "/" + relative_path
        if self.workspace is not None:
            self.workspace._path(path, write=True)
        size = local_file.stat().st_size
        with local_file.open("rb") as source:
            sha = hashlib.file_digest(source, "sha256").hexdigest()
        mime = mimetypes.guess_type(local_file.name)[0] or "application/octet-stream"
        if mime not in {"image/png", "image/jpeg", "image/webp", "video/mp4"}:
            raise ValueError("生成媒体格式不支持")
        try:
            with self.operation() as sandbox:
                self._check(sandbox, path, size)
                row = self.manager.store.get(self.scope["user_id"], self.scope["thread_id"])
                if not row or not row.get("storage_key"):
                    raise ValueError("未找到当前会话的 COS 存储映射")
                key = mounted_object_key(self.settings, row["storage_key"], path)
                client = cos_client(self.settings, region=self.region)
                client.upload_file(Bucket=self.bucket, Key=key, LocalFilePath=str(local_file),
                    PartSize=getattr(self.settings, "image_upload_part_size_mb", 10),
                    MAXThread=getattr(self.settings, "image_upload_max_threads", 5), EnableMD5=False,
                    ContentType=mime, ACL="private", Metadata={"x-cos-meta-sha256": sha})
                # Live mounts may cache a negative lookup. Repair visibility
                # through the same mount before reporting a reusable path.
                if not self._check(sandbox, path, size, sha):
                    self._check(sandbox, path, size)
                    with local_file.open("rb") as source:
                        sandbox.files.write(path, source, user=self.settings.sandbox_user, request_timeout=120)
                    self.manager.provider.flush(sandbox)
                    if not self._check(sandbox, path, size, sha):
                        raise ValueError("生成结果已上传，但沙箱读取校验失败")
                self.manager.provider.flush(sandbox)
                head = client.head_object(Bucket=self.bucket, Key=key)
                if int(head["Content-Length"]) != size:
                    raise ValueError("生成结果持久化校验失败")
                client.put_object_acl(Bucket=self.bucket, Key=key, ACL="private")
                options = dict(bucket=self.bucket, region=self.region, key=key, name=relative.name,
                               mime_type=mime, size=size, etag=head["ETag"])
                return dict(path=path, file_name=relative.name, mime_type=mime, size_bytes=size,
                    url=artifact_url(self.settings, self.scope, **options),
                    preview_url=artifact_url(self.settings, self.scope, **options, inline=True))
        except ValueError:
            raise
        except Exception:
            # SDK exception strings can contain credentials and signed URLs.
            raise ValueError("生成结果保存失败，请检查当前会话沙箱及 COS 存储配置") from None
