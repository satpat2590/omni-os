"""Raga host API. Loopback origin behind a separately managed HTTPS ingress."""

import asyncio
import hashlib
import io
import json
import mimetypes
import re
import struct
import time
import uuid
import wave
from collections import deque
from contextlib import closing, suppress

import mutagen
import psycopg2
from aiohttp import web

from . import db, host

PREFIX = "/api/raga/v1"


def transaction(dsn, fn, *args):
    with closing(db.connect(dsn)) as conn, conn, conn.cursor() as cur:
        return fn(cur, *args)


def limits(header, size):
    if not header:
        return 0, size
    match = re.fullmatch(r"bytes=(\d{0,19})-(\d{0,19})", header)
    if match:
        left, right = match.groups()
        if left or right:
            start = int(left) if left else max(0, size - int(right))
            end = min(size, int(right) + 1) if right and left else size
            if start < end:
                return start, end
    raise web.HTTPRequestRangeNotSatisfiable(
        headers={"Content-Range": f"bytes */{size}"}
    )


def identifier(req):
    try:
        return str(uuid.UUID(req.match_info["id"]))
    except ValueError:
        raise web.HTTPNotFound() from None


async def body(req):
    if req.content_length is None or req.content_length > 1024 * 1024:
        raise web.HTTPBadRequest()
    value = await req.json()
    if not isinstance(value, dict):
        raise web.HTTPBadRequest()
    return value


def create_app(dsn, refresh=60):
    attempts = deque()
    slots = asyncio.Semaphore(8)

    async def call(fn, *args):
        async with slots:
            return await asyncio.to_thread(transaction, dsn, fn, *args)

    async def auth(req, scope=None):
        token = req.headers.get("Authorization", "")
        if not token.startswith("Bearer ") or len(token) > 128:
            raise web.HTTPUnauthorized()
        scopes = await call(host.authorize, token[7:])
        if scopes is None:
            raise web.HTTPUnauthorized()
        if scope and scope not in scopes:
            raise web.HTTPForbidden()
        return scopes

    @web.middleware
    async def guard(req, handler):
        if req.headers.get("Origin"):
            raise web.HTTPForbidden()
        now = time.monotonic()
        while attempts and attempts[0] < now - 60:
            attempts.popleft()
        if len(attempts) >= 1200:
            raise web.HTTPTooManyRequests(headers={"Retry-After": "60"})
        attempts.append(now)
        try:
            if handler is not pair:
                await auth(
                    req,
                    "projects"
                    if handler in (projects, project, assets)
                    else (
                        "library" if handler is artwork else req.match_info.route.name
                    ),
                )
            response = await handler(req)
            response.headers["Cache-Control"] = "no-store"
            return response
        except web.HTTPException:
            raise
        except (ValueError, UnicodeError):
            raise web.HTTPBadRequest() from None
        except (db.RagaDBError, psycopg2.Error, OSError):
            # Do not pass file paths, DSNs or query data into HTTP error logs.
            raise web.HTTPServiceUnavailable() from None

    app = web.Application(middlewares=[guard], client_max_size=32 * 1024 * 1024)

    async def pair(req):
        payload = await body(req)
        name = payload.get("name")
        code = payload.get("code")
        if (
            not isinstance(name, str)
            or not 1 <= len(name.strip()) <= 80
            or not isinstance(code, str)
            or len(code) > 100
        ):
            raise web.HTTPBadRequest()
        result = await call(host.exchange, code, name.strip())
        if not result:
            raise web.HTTPUnauthorized()
        return web.json_response(result)

    async def library(req):
        return web.json_response(await call(host.library))

    def cover(cur, track):
        data = host.open_audio(cur, track)
        if not data:
            return None
        with data[0] as file:
            try:
                source = mutagen.File(file)
                pics = getattr(source, "pictures", [])
                tags = getattr(source, "tags", None)
                if pics:
                    return pics[0].data
                if tags and hasattr(tags, "getall") and tags.getall("APIC"):
                    return tags.getall("APIC")[0].data
                if tags and tags.get("covr"):
                    return bytes(tags["covr"][0])
            except mutagen.MutagenError:
                return None
        return None

    async def artwork(req):
        image = await call(cover, identifier(req))
        if not image or len(image) > 8_000_000:
            raise web.HTTPNotFound()
        if image.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        elif image.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        else:
            raise web.HTTPNotFound()
        return web.Response(
            body=image, content_type=mime, headers={"X-Content-Type-Options": "nosniff"}
        )

    async def health(req):
        scopes = await auth(req)
        return web.json_response(
            {
                "version": 1,
                "changes": {
                    k: v for k, v in (await call(revisions)).items() if k in scopes
                },
            }
        )

    async def stream(req):
        track = identifier(req)
        data = await call(host.open_audio, track)
        if not data:
            raise web.HTTPNotFound()
        file, size, ext = data
        with file:
            header = req.headers.get("Range")
            start, end = limits(header, size)
            headers = {
                "Content-Type": mimetypes.guess_type("audio" + ext)[0]
                or "application/octet-stream",
                "Accept-Ranges": "bytes",
                "Content-Length": str(end - start),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            }
            if header:
                headers["Content-Range"] = f"bytes {start}-{end - 1}/{size}"
            result = web.StreamResponse(status=206 if header else 200, headers=headers)
            await result.prepare(req)
            if req.method == "HEAD":
                return result
            file.seek(start)
            remaining = end - start
            last = time.monotonic()
            while remaining:
                if time.monotonic() - last >= 2:
                    try:
                        await auth(req, "stream")
                        if not await call(host.shared, track):
                            raise web.HTTPForbidden()
                    except web.HTTPException:
                        if req.transport:
                            req.transport.close()
                        return result
                    last = time.monotonic()
                chunk = await asyncio.to_thread(file.read, min(131072, remaining))
                if not chunk:
                    break
                await result.write(chunk)
                remaining -= len(chunk)
            return result

    def list_projects(cur):
        cur.execute("select id,revision from raga.projects order by id")
        return [{"id": i, "revision": r} for i, r in cur.fetchall()]

    async def projects(req):
        return web.json_response(await call(list_projects))

    def read_project(cur, key, revision):
        cur.execute(
            """select revision,data from raga.revisions where project=%s
                    and (%s is null or revision=%s) order by revision desc limit 1""",
            (key, revision, revision),
        )
        row = cur.fetchone()
        if not row:
            raise web.HTTPNotFound()
        return {"id": key, "revision": row[0], "data": row[1]}

    async def project(req):
        key = identifier(req)
        if req.method == "PUT":
            data = await body(req)
            base = data.get("base")
            if (
                type(base) is not int
                or not 0 <= base < 2147483647
                or not isinstance(data.get("data"), dict)
            ):
                raise web.HTTPBadRequest()
            json.dumps(data["data"], allow_nan=False)
            result = await call(host.save, key, base, data["data"])
            if not result:
                raise web.HTTPConflict(text="Project has a newer revision")
        else:
            rev = int(req.query["revision"]) if "revision" in req.query else None
            result = await call(read_project, key, rev)
        return web.json_response(result)

    def asset_query(cur, key, audio):
        if audio is not None:
            cur.execute(
                "insert into raga.assets values (%s,%s) on conflict do nothing",
                (key, audio),
            )
            return key
        cur.execute("select audio from raga.assets where digest=%s", (key,))
        row = cur.fetchone()
        if not row:
            raise web.HTTPNotFound()
        return bytes(row[0])

    async def assets(req):
        if req.method == "POST":
            data = await req.read()
            try:
                with wave.open(io.BytesIO(data)) as wav:
                    frames = wav.getnframes()
                    expected = frames * wav.getnchannels() * wav.getsampwidth()
                    if (
                        wav.getnchannels() not in (1, 2)
                        or not 8000 <= wav.getframerate() <= 192000
                        or not 0 < expected <= len(data)
                        or len(wav.readframes(frames)) != expected
                    ):
                        raise web.HTTPUnsupportedMediaType()
            except (wave.Error, EOFError, struct.error, ValueError, RuntimeError):
                raise web.HTTPUnsupportedMediaType() from None
            key = hashlib.sha256(data).hexdigest()
            return web.json_response({"id": await call(asset_query, key, data)})
        return web.Response(
            body=await call(asset_query, req.match_info["id"], None),
            content_type="audio/wav",
        )

    def revisions(cur):
        cur.execute("select kind,version from raga.host_changes")
        return dict(cur.fetchall())

    async def events(req):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(req)
        previous = None
        while not ws.closed:
            try:
                scopes = await auth(req)
            except web.HTTPException:
                await ws.close(code=1008)
                break
            values = {k: v for k, v in (await call(revisions)).items() if k in scopes}
            if values != previous:
                await ws.send_json(values)
                previous = values
            try:
                await ws.receive(timeout=2)
            except TimeoutError:
                pass
        return ws

    async def watch(app):
        async def poll():
            while True:
                try:
                    await call(host.scan)
                except (db.RagaDBError, psycopg2.Error, OSError):
                    app.logger.warning("Raga folder refresh failed")
                await asyncio.sleep(refresh)

        task = asyncio.create_task(poll())
        yield
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    if refresh:
        app.cleanup_ctx.append(watch)
    router = app.router
    router.add_get(PREFIX + "/health", health)
    router.add_get(PREFIX + "/tracks/{id}/artwork", artwork, name="artwork")
    router.add_post(PREFIX + "/pair", pair)
    router.add_get(PREFIX + "/library", library, name="library")
    router.add_get(PREFIX + "/tracks/{id}/stream", stream, name="stream")
    router.add_get(PREFIX + "/events", events)
    for path, methods, handler in [
        ("/projects", ["GET"], projects),
        ("/projects/{id}", ["GET", "PUT"], project),
        ("/assets", ["POST"], assets),
        ("/assets/{id}", ["GET"], assets),
    ]:
        for method in methods:
            router.add_route(method, PREFIX + path, handler)

    return app


def run(port):
    web.run_app(create_app(db.dsn()), host="127.0.0.1", port=port, access_log=None)
