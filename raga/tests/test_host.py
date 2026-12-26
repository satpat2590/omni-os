import asyncio
import io
import uuid
import wave
from contextlib import closing

from raga import db, host


def test_upgrade_existing_library(raga_dsn, monkeypatch):
    files = db.migration_files()
    with closing(db.connect(raga_dsn)) as c:
        with monkeypatch.context() as m:
            m.setattr(db, "migration_files", lambda: files[:1])
            assert db.migrate(c) == ["001_raga"]
        with c, c.cursor() as cur:
            cur.execute(
                "insert into raga.item_tags(provider,item_type,item_id,tag,source) values ('local','track','file','music','manual')"
            )
        assert db.migrate(c) == ["002_host", "003_rhythm"]
        with c, c.cursor() as cur:
            cur.execute(files[1].read_text())
            cur.execute("select tag from raga.item_tags")
            assert cur.fetchone() == ("music",)


def test_scope_expiry_and_revocation(conn):
    with conn, conn.cursor() as cur:
        code = host.invite(cur, ["stream"])
        cur.execute("update raga.invitations set expires=now()")
        assert not host.exchange(cur, code, "expired")
        device = host.exchange(cur, host.invite(cur, ["library"]), "desktop")
        assert host.authorize(cur, device["token"]) == ["library"]
        cur.execute("update raga.clients set revoked=now()")
        assert host.authorize(cur, device["token"]) is None


def test_private_host(conn, raga_dsn, tmp_path):
    from aiohttp.test_utils import TestClient, TestServer

    from raga.server import PREFIX, create_app

    root = tmp_path.resolve() / "library"
    sub = root / "set"
    sub.mkdir(parents=True)
    track = sub / "test.wav"
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1, 1, 44100, 0, "NONE", "NONE"))
        wav.writeframes(b"123456789")
    audio = buf.getvalue()
    track.write_bytes(audio)
    (root / "other.txt").write_text("private")
    (root / "link.wav").symlink_to(track)
    with conn, conn.cursor() as cur:
        for p in (root, sub):
            cur.execute(
                "insert into raga.roots(id,path) values(%s,%s)",
                (str(uuid.uuid4()), str(p)),
            )
        host.scan(cur)
        code = host.invite(cur, ["library", "stream", "projects"])
        limited = host.invite(cur, ["library"])

    async def run():
        async with TestClient(TestServer(create_app(raga_dsn, refresh=0))) as client:
            assert (await client.get(PREFIX + "/library")).status == 401

            async def pair(key):
                return await client.post(
                    PREFIX + "/pair", json={"name": "client", "code": key}
                )

            device = await (await pair(code)).json()
            assert (await pair(code)).status == 401
            headers = {"Authorization": "Bearer " + device["token"]}
            weak = {
                "Authorization": "Bearer "
                + (await (await pair(limited)).json())["token"]
            }
            lib = await (await client.get(PREFIX + "/library", headers=headers)).json()
            assert len(lib["tracks"]) == 1 and len(lib["tracks"][0]["roots"]) == 2
            assert str(root) not in str(lib)
            url = PREFIX + "/tracks/" + lib["tracks"][0]["id"] + "/stream"
            assert (await client.get(url, headers=weak)).status == 403
            for spec, expected in [
                ("0-3", b"RIFF"),
                ("-3", b"789"),
                ("44-", b"123456789"),
            ]:
                response = await client.get(
                    url, headers={**headers, "Range": "bytes=" + spec}
                )
                assert response.status == 206 and await response.read() == expected
            assert (
                await client.get(url, headers={**headers, "Range": "bytes=999-"})
            ).status == 416
            track.unlink()
            track.symlink_to(root / "other.txt")
            assert (await client.get(url, headers=headers)).status == 404
            key = PREFIX + "/projects/" + str(uuid.uuid4())
            assert (await client.get(key, headers=weak)).status == 403
            assert (
                await client.get(PREFIX + "/assets/test", headers=weak)
            ).status == 403
            async with client.ws_connect(PREFIX + "/events", headers=headers) as ws:
                assert "library" in await ws.receive_json(timeout=3)

            async def save(base):
                return await client.put(
                    key,
                    headers=headers,
                    json={"base": base, "data": {"tempo": 120 + base}},
                )

            assert (await save(0)).status == 200
            assert sorted(x.status for x in await asyncio.gather(save(1), save(1))) == [
                200,
                409,
            ]
            assert (
                await (await client.get(key + "?revision=1", headers=headers)).json()
            )["data"]["tempo"] == 120
            assert (
                await client.post(
                    PREFIX + "/assets", headers=headers, data=b"RIFF1234WAVE"
                )
            ).status == 415
            asset = await (
                await client.post(PREFIX + "/assets", headers=headers, data=audio)
            ).json()
            assert (
                await (
                    await client.get(PREFIX + "/assets/" + asset["id"], headers=headers)
                ).read()
                == audio
            )
            with conn, conn.cursor() as cur:
                cur.execute("update raga.clients set revoked=now()")
            assert (
                await client.get(PREFIX + "/library", headers=headers)
            ).status == 401

    asyncio.run(run())


def test_partial_scan_and_live_grant(conn, tmp_path, monkeypatch):
    (tmp_path / "track.mp3").write_bytes(b"audio")
    with conn, conn.cursor() as cur:
        cur.execute(
            "insert into raga.roots(id,path) values(%s,%s)",
            (str(uuid.uuid4()), str(tmp_path.resolve())),
        )
        host.scan(cur)
        track = host.library(cur)["tracks"][0]["id"]

        def partial(root, *, followlinks, onerror):
            onerror(PermissionError())
            return []

        monkeypatch.setattr(host.os, "walk", partial)
        host.scan(cur)
        assert host.shared(cur, track)
        opened = host.open_audio(cur, track)
        with opened[0]:
            cur.execute("delete from raga.roots")
            assert not host.shared(cur, track)
