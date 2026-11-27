"""One-owner Telegram pilot. Long polling requires outbound access only."""
import asyncio
import os
import sys
import time
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def handle(update, owner, call, telegram, now):
    callback = update.get("callback_query")
    message = callback.get("message", {}) if callback else update.get("message", {})
    chat = message.get("chat", {})
    sender = (callback or message).get("from", {})
    if chat.get("type") != "private" or chat.get("id") != owner or sender.get("id") != owner:
        return
    async def say(text, **extra):
        await telegram("sendMessage", {"chat_id":owner,"text":text, **extra})

    if callback:
        data = callback.get("data", "").split(":")
        if len(data) != 4 or data[0] != "done" or not all(x.isascii() and x.isdecimal() for x in data[1:]):
            return
        task_id, original, issued = map(int, data[1:])
        expired = not 0 <= now-issued <= 600
        ack = {"callback_query_id": callback["id"]}
        if expired:
            ack["text"] = "Expired. Send /done again."
        try:
            await telegram("answerCallbackQuery", ack)
        except RuntimeError:
            # Telegram can expire its UI acknowledgement while redelivering the update.
            pass
        if expired:
            return
        result = await call("atma_complete_task", {"task_id":task_id,"request_id":f"telegram:{owner}:{original}"})
        await say(f'{result["message"]}. Receipt for task {task_id}.')
        return

    parts = message.get("text","").split()
    if parts == ["/tasks"]:
        tasks = await call("atma_list_active_tasks", {})
        lines = []
        for task in tasks:
            progress = task.get("progress")
            count = f' ({progress["done"]}/{progress["target"]})' if progress else ""
            lines.append(f'{task["id"]} · {task["title"]}{count}')
        # Telegram limits message length. Each task title is at most 255 characters.
        for i in range(0,len(lines),10):
            await say("\n".join(lines[i:i+10]))
        if not lines:
            await say("No active tasks.")
    elif len(parts) == 2 and parts[0] == "/done" and parts[1].isascii() and parts[1].isdecimal():
        task = await call("atma_get_task", {"task_id":int(parts[1])})
        if not task["is_active"] or (task.get("progress") or {}).get("can_check_in") is False:
            await say("This task is closed or already credited for today.")
            return
        issued = message["date"]
        if not 0 <= now-issued <= 600:
            await say("That request expired. Send /done again.")
            return
        data = f'done:{task["id"]}:{update["update_id"]}:{issued}'
        await say(f'Log a check-in now for “{task["title"]}”?',
                  reply_markup={"inline_keyboard":[[{"text":"Confirm check-in","callback_data":data}]]})
    else:
        await say("Use /tasks for progress or /done TASK_ID to confirm a check-in.")


async def main():
    owner = int(os.environ["ATMA_TELEGRAM_USER_ID"])
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    root = Path(__file__).resolve().parents[2]
    params = StdioServerParameters(command=sys.executable, args=[str(root/"scripts/atma_agent.py"),"serve"],
                                   env={"ATMA_CONNECTION_FILE":os.environ["ATMA_CONNECTION_FILE"]})
    async with stdio_client(params) as streams, ClientSession(*streams) as session, httpx.AsyncClient(timeout=40) as http:
        await session.initialize()
        async def call(name, args):
            reply = await session.call_tool(name,args)
            if reply.isError or reply.structuredContent is None:
                raise ValueError("Atma could not perform the requested operation")
            data = reply.structuredContent
            return data["result"] if set(data) == {"result"} else data
        async def telegram(method, body):
            try:
                res = await http.post(f"https://api.telegram.org/bot{token}/{method}",json=body)
                if res.is_success and res.json().get("ok"):
                    return res.json()["result"]
            except httpx.HTTPError:
                pass
            raise RuntimeError(f"Telegram {method} unavailable")
        offset = None
        while True:
            try:
                params = {"timeout":25,"allowed_updates":["message","callback_query"]}
                if offset is not None:
                    params["offset"] = offset
                for update in await telegram("getUpdates",params):
                    try:
                        await handle(update,owner,call,telegram,int(time.time()))
                    except ValueError:
                        await telegram("sendMessage",{"chat_id":owner,"text":"Atma could not confirm that request. Check /tasks."})
                    offset = update["update_id"] + 1
            except RuntimeError as exc:
                print(str(exc),file=sys.stderr)
                await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(main())
