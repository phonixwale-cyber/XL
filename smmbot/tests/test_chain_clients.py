"""TronGrid, BSC JSON-RPC and toncenter clients (respx): parsing, pagination, errors, 429, HTML, timeouts."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
import respx
from aiogram.methods import SendMessage

from app.db.models import WatcherState
from app.payments.addresses import evm_topic_address, tron_to_hex
from app.payments.base import NetworkConfigError, NetworkError
from app.payments.bep20 import TRANSFER_TOPIC, USDT_BEP20, Bep20Network
from app.payments.ton import TonNetwork, decode_comment, nano_to_ton, ton_to_nano
from app.payments.trc20 import USDT_TRC20, Trc20Network
from app.payments.watcher import ALERT_AFTER, InvoiceExpiryWorker, PaymentWatcher
from app.utils.timeutil import utcnow
from tests.conftest import BEP20_ADDR, OWNER_TG, TON_ADDR, TRC20_ADDR, USER_TG, create_user, set_fx

TG = "https://trongrid.test"
RPC1, RPC2 = "https://rpc1.test", "https://rpc2.test"
TC = "https://toncenter.test/api/v2"


def trc_row(
    value: str = "10370000", contract: str = USDT_TRC20, to: str = TRC20_ADDR, tx: str = "tx1", ts: int | None = None
):
    return {
        "transaction_id": tx,
        "token_info": {"symbol": "USDT", "address": contract, "decimals": 6},
        "block_timestamp": ts or int(datetime.now(UTC).timestamp() * 1000),
        "from": "TSenderAddressxxxxxxxxxxxxxxxxxxxx",
        "to": to,
        "type": "Transfer",
        "value": value,
    }


def make_trc(http) -> Trc20Network:
    return Trc20Network(TRC20_ADDR, "trongrid-key", http, base_url=TG, backoff=0, retries=2)


# ------------------------------------------------------------------ TRC20
@respx.mock
async def test_trc20_fetch_paginates_and_rechecks_contract(http):
    route = respx.get(f"{TG}/v1/accounts/{TRC20_ADDR}/transactions/trc20").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "success": True,
                    "data": [trc_row(), trc_row(contract="TFakeToken", tx="fake")],
                    "meta": {"fingerprint": "fp1"},
                },
            ),
            httpx.Response(
                200,
                json={
                    "success": True,
                    "data": [trc_row("5000000", tx="tx2"), trc_row(to="TOtherAddress", tx="x")],
                    "meta": {},
                },
            ),
        ]
    )
    net = make_trc(http)
    result = await net.fetch_incoming(None)
    assert [t.tx_id for t in result.transfers] == ["tx1", "tx2"]
    assert result.transfers[0].amount == Decimal("10.37") and result.transfers[0].token_contract == USDT_TRC20
    first_req = route.calls[0].request
    assert first_req.headers["TRON-PRO-API-KEY"] == "trongrid-key"
    params = dict(first_req.url.params)
    assert (
        params["only_confirmed"] == "true" and params["only_to"] == "true" and params["contract_address"] == USDT_TRC20
    )
    assert route.calls[1].request.url.params["fingerprint"] == "fp1"
    assert int(result.cursor) >= int(params["min_timestamp"])


@respx.mock
async def test_trc20_retries_429_and_5xx_then_fails(http):
    route = respx.get(f"{TG}/v1/accounts/{TRC20_ADDR}/transactions/trc20").mock(
        side_effect=[httpx.Response(429), httpx.Response(503), httpx.Response(200, json={"success": True, "data": []})]
    )
    result = await make_trc(http).fetch_incoming("1000")
    assert result.transfers == [] and route.call_count == 3
    respx.get(f"{TG}/v1/accounts/{TRC20_ADDR}/transactions/trc20").mock(side_effect=httpx.ReadTimeout("t"))
    with pytest.raises(NetworkError):
        await make_trc(http).fetch_incoming("1000")
    respx.get(f"{TG}/v1/accounts/{TRC20_ADDR}/transactions/trc20").mock(return_value=httpx.Response(200, text="<html>"))
    with pytest.raises(NetworkError):
        await make_trc(http).fetch_incoming("1000")
    respx.get(f"{TG}/v1/accounts/{TRC20_ADDR}/transactions/trc20").mock(return_value=httpx.Response(401, json={}))
    with pytest.raises(NetworkError):
        await make_trc(http).fetch_incoming("1000")
    respx.get(f"{TG}/v1/accounts/{TRC20_ADDR}/transactions/trc20").mock(
        return_value=httpx.Response(200, json={"success": False})
    )
    with pytest.raises(NetworkError):
        await make_trc(http).fetch_incoming("1000")


@respx.mock
async def test_trc20_decimals_check(http):
    respx.post(f"{TG}/wallet/triggerconstantcontract").mock(
        return_value=httpx.Response(200, json={"constant_result": ["0" * 63 + "6"]})
    )
    await make_trc(http).startup_check()
    respx.post(f"{TG}/wallet/triggerconstantcontract").mock(
        return_value=httpx.Response(200, json={"constant_result": ["0" * 62 + "12"]})
    )
    with pytest.raises(NetworkConfigError):
        await make_trc(http).startup_check()
    respx.post(f"{TG}/wallet/triggerconstantcontract").mock(return_value=httpx.Response(200, json={}))
    with pytest.raises(NetworkError):
        await make_trc(http).startup_check()


@respx.mock
async def test_trc20_lookup_tx(http):
    our_hex = tron_to_hex(TRC20_ADDR)[2:]
    contract_hex = tron_to_hex(USDT_TRC20)[2:]
    info = {
        "id": "abc",
        "blockTimeStamp": 1_700_000_000_000,
        "receipt": {"result": "SUCCESS"},
        "log": [
            {
                "address": contract_hex,
                "topics": [
                    "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef",
                    "0" * 24 + "11" * 20,
                    "0" * 24 + our_hex,
                ],
                "data": hex(10_370_000)[2:].rjust(64, "0"),
            },
            {
                "address": "22" * 20,
                "topics": [
                    "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef",
                    "0" * 24 + "11" * 20,
                    "0" * 24 + our_hex,
                ],
                "data": hex(1)[2:].rjust(64, "0"),
            },
            {"address": contract_hex, "topics": ["deadbeef"], "data": "00"},
        ],
    }
    respx.post(f"{TG}/walletsolidity/gettransactioninfobyid").mock(return_value=httpx.Response(200, json=info))
    found = await make_trc(http).lookup_tx("0xABC")
    assert len(found) == 2
    assert found[0].amount == Decimal("10.37") and found[0].token_contract == USDT_TRC20
    assert found[1].token_contract != USDT_TRC20  # fake token is reported, never matched
    respx.post(f"{TG}/walletsolidity/gettransactioninfobyid").mock(return_value=httpx.Response(200, json={}))
    assert await make_trc(http).lookup_tx("abc") == []
    respx.post(f"{TG}/walletsolidity/gettransactioninfobyid").mock(
        return_value=httpx.Response(200, json={"id": "x", "receipt": {"result": "REVERT"}})
    )
    assert await make_trc(http).lookup_tx("abc") == []


# ------------------------------------------------------------------ BEP20
def rpc_router(handlers: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        method = body["method"]
        result = handlers[method](body["params"]) if callable(handlers[method]) else handlers[method]
        if isinstance(result, httpx.Response):
            return result
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    return handler


def bsc_log(value: int, block: int = 105, log_index: int = 3, to: str = BEP20_ADDR, contract: str = USDT_BEP20) -> dict:
    return {
        "address": contract.lower(),
        "topics": [TRANSFER_TOPIC, evm_topic_address("0x" + "22" * 20), evm_topic_address(to)],
        "data": hex(value),
        "blockNumber": hex(block),
        "transactionHash": "0xTX" + str(block),
        "logIndex": hex(log_index),
        "removed": False,
    }


def make_bep(http, urls=None) -> Bep20Network:
    return Bep20Network(BEP20_ADDR, urls or [RPC1, RPC2], http, confirmations=15, block_range=50, backoff=0)


@respx.mock
async def test_bep20_startup_check(http):
    respx.post(RPC1).mock(side_effect=rpc_router({"eth_chainId": "0x38", "eth_call": "0x" + "0" * 62 + "12"}))
    await make_bep(http).startup_check()
    respx.post(RPC1).mock(side_effect=rpc_router({"eth_chainId": "0x1", "eth_call": "0x12"}))
    with pytest.raises(NetworkConfigError):
        await make_bep(http).startup_check()
    respx.post(RPC1).mock(side_effect=rpc_router({"eth_chainId": "0x38", "eth_call": "0x6"}))
    with pytest.raises(NetworkConfigError):
        await make_bep(http).startup_check()


@respx.mock
async def test_bep20_fetch_logs_with_confirmations_and_failover(http):
    calls: list[dict] = []

    def get_logs(params):
        calls.append(params[0])
        return [
            bsc_log(10_370_000_000_000_000_000),
            bsc_log(5, to="0x" + "33" * 20, log_index=4),
            {**bsc_log(1), "removed": True},
        ]

    respx.post(RPC1).mock(return_value=httpx.Response(503))
    respx.post(RPC2).mock(
        side_effect=rpc_router(
            {
                "eth_blockNumber": hex(130),
                "eth_getLogs": get_logs,
                "eth_getBlockByNumber": {"timestamp": hex(1_700_000_000)},
            }
        )
    )
    net = make_bep(http)
    result = await net.fetch_incoming("100")
    assert result.cursor == "115"  # head 130 - 15 confirmations
    assert calls[0]["fromBlock"] == hex(101) and calls[0]["toBlock"] == hex(115)
    assert calls[0]["topics"][2] == evm_topic_address(BEP20_ADDR)
    assert len(result.transfers) == 1
    tr = result.transfers[0]
    assert tr.amount == Decimal("10.37") and tr.sub_index == "3" and tr.token_contract == USDT_BEP20.lower()
    assert tr.block_time == datetime.fromtimestamp(1_700_000_000, tz=UTC)
    # first run: start at the safe head; nothing new yet
    empty = await net.fetch_incoming(None)
    assert empty.cursor == "115" and empty.transfers == []


@respx.mock
async def test_bep20_rpc_errors(http):
    respx.post(RPC1).mock(
        return_value=httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": {"message": "limit"}})
    )
    respx.post(RPC2).mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(NetworkError):
        await make_bep(http).head()
    respx.post(RPC1).mock(return_value=httpx.Response(200, text="<html>"))
    respx.post(RPC2).mock(return_value=httpx.Response(200, json=[1]))
    with pytest.raises(NetworkError):
        await make_bep(http).head()
    with pytest.raises(ValueError):
        Bep20Network(BEP20_ADDR, [], http)


@respx.mock
async def test_bep20_lookup_tx(http):
    receipt = {
        "status": "0x1",
        "blockNumber": hex(100),
        "logs": [bsc_log(2 * 10**18, block=100), bsc_log(1, to="0x" + "44" * 20)],
    }
    respx.post(RPC1).mock(
        side_effect=rpc_router(
            {
                "eth_getTransactionReceipt": receipt,
                "eth_blockNumber": hex(200),
                "eth_getBlockByNumber": {"timestamp": hex(1_700_000_000)},
            }
        )
    )
    found = await make_bep(http).lookup_tx("abc")
    assert len(found) == 1 and found[0].amount == Decimal(2)
    respx.post(RPC1).mock(
        side_effect=rpc_router(
            {
                "eth_getTransactionReceipt": receipt,
                "eth_blockNumber": hex(105),
                "eth_getBlockByNumber": {"timestamp": "0x1"},
            }
        )
    )
    assert await make_bep(http).lookup_tx("0xabc") == []  # not enough confirmations
    respx.post(RPC1).mock(side_effect=rpc_router({"eth_getTransactionReceipt": None}))
    assert await make_bep(http).lookup_tx("0xabc") == []


# ------------------------------------------------------------------ TON
def ton_tx(
    lt: int,
    comment: str | None = "INV-ABC234",
    value: int = 2_000_000_000,
    source: str = "EQsender",
    dest: str = TON_ADDR,
    bounced: bool = False,
    utime: int | None = None,
) -> dict:
    msg_data = (
        {"@type": "msg.dataText", "text": base64.b64encode(comment.encode()).decode()}
        if comment
        else {"@type": "msg.dataRaw"}
    )
    return {
        "utime": utime or int(datetime.now(UTC).timestamp()),
        "transaction_id": {"lt": str(lt), "hash": base64.b64encode(lt.to_bytes(32, "big")).decode()},
        "in_msg": {
            "source": source,
            "destination": dest,
            "value": str(value),
            "msg_data": msg_data,
            "message": comment or "",
            "bounced": bounced,
        },
        "out_msgs": [],
    }


def make_ton(http, key: str | None = "toncenter-key") -> TonNetwork:
    net = TonNetwork(TON_ADDR, http, api_key=key, base_url=TC, backoff=0, retries=2)
    net.min_interval = 0
    return net


def test_ton_helpers():
    assert nano_to_ton("2500000000") == Decimal("2.5")
    assert ton_to_nano(Decimal("2.5")) == 2_500_000_000
    assert decode_comment({"msg_data": {"@type": "msg.dataText", "text": base64.b64encode(b" hi ").decode()}}) == "hi"
    assert decode_comment({"message": "plain"}) == "plain"
    assert decode_comment({"msg_data": {"@type": "msg.dataText", "text": "!!notbase64"}, "message": ""}) is None
    assert TonNetwork(TON_ADDR, httpx.AsyncClient()).min_interval > 1  # no key -> ~1 rps


@respx.mock
async def test_ton_fetch_filters_and_paginates(http):
    page1 = [ton_tx(160), ton_tx(159, source=""), ton_tx(158, bounced=True), ton_tx(157, dest="0:" + "00" * 32)]
    page1 += [ton_tx(156 - i, comment=None) for i in range(46)]  # full page of 50
    page2 = [page1[-1], ton_tx(105)]
    route = respx.get(f"{TC}/getTransactions").mock(
        side_effect=[
            httpx.Response(200, json={"ok": True, "result": page1}),
            httpx.Response(200, json={"ok": True, "result": page2}),
        ]
    )
    result = await make_ton(http).fetch_incoming("100")
    lts = [int(t.sub_index) for t in result.transfers]
    assert 160 in lts and 159 not in lts and 158 not in lts and 157 not in lts and 105 in lts
    assert result.cursor == "160"
    first = next(t for t in result.transfers if t.sub_index == "160")
    assert first.comment == "INV-ABC234" and first.amount == Decimal(2)
    assert route.calls[0].request.headers["X-API-Key"] == "toncenter-key"
    assert route.calls[0].request.url.params["to_lt"] == "100"
    assert route.calls[1].request.url.params["lt"] == str(page1[-1]["transaction_id"]["lt"])


@respx.mock
async def test_ton_first_run_and_errors(http):
    old = ton_tx(10, utime=int((datetime.now(UTC) - timedelta(hours=2)).timestamp()))
    respx.get(f"{TC}/getTransactions").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": [ton_tx(11), old]})
    )
    first = await make_ton(http).fetch_incoming(None)
    assert first.cursor == "11" and [t.sub_index for t in first.transfers] == ["11"]
    respx.get(f"{TC}/getTransactions").mock(side_effect=[httpx.Response(429), httpx.Response(500), httpx.Response(502)])
    with pytest.raises(NetworkError):
        await make_ton(http).fetch_incoming("5")
    respx.get(f"{TC}/getTransactions").mock(return_value=httpx.Response(200, json={"ok": False, "error": "bad"}))
    with pytest.raises(NetworkError):
        await make_ton(http).fetch_incoming("5")
    respx.get(f"{TC}/getTransactions").mock(return_value=httpx.Response(200, text="<html>"))
    with pytest.raises(NetworkError):
        await make_ton(http).fetch_incoming("5")
    respx.get(f"{TC}/getTransactions").mock(side_effect=httpx.ConnectTimeout("t"))
    with pytest.raises(NetworkError):
        await make_ton(http).fetch_incoming("5")


@respx.mock
async def test_ton_lookup_and_startup(http):
    tx = ton_tx(77)
    respx.get(f"{TC}/getTransactions").mock(return_value=httpx.Response(200, json={"ok": True, "result": [tx]}))
    hex_hash = (77).to_bytes(32, "big").hex()
    found = await make_ton(http).lookup_tx(hex_hash)
    assert len(found) == 1 and found[0].sub_index == "77"
    assert await make_ton(http).lookup_tx("not-a-hash") == []
    assert await make_ton(http).lookup_tx((78).to_bytes(32, "big").hex()) == []
    respx.get(f"{TC}/getAddressBalance").mock(return_value=httpx.Response(200, json={"ok": True, "result": "1"}))
    await make_ton(http).startup_check()


# ------------------------------------------------------------------ watcher
@respx.mock
async def test_watcher_credits_and_persists_cursor(ctx):
    from app.payments.invoices import InvoiceService

    async with ctx.sessionmaker() as s:
        await set_fx(s, ctx.config, "80")
        user = await create_user(s, USER_TG)
        inv = await InvoiceService(s, ctx.config, ctx.fx, ctx.prices).create(user, ctx.networks["trc20"], Decimal(10))
        await s.commit()
    raw = str(int(inv.amount * 10**6))
    respx.get(f"{TG}/v1/accounts/{TRC20_ADDR}/transactions/trc20").mock(
        return_value=httpx.Response(200, json={"success": True, "data": [trc_row(raw), trc_row("1", tx="stray")]})
    )
    watcher = PaymentWatcher(ctx, ctx.networks["trc20"])
    delay = await watcher.tick()
    assert delay == 300.0  # invoice paid -> nothing active -> slow cadence
    async with ctx.sessionmaker() as s:
        state = await s.get(WatcherState, "trc20")
        assert state.cursor and state.last_success_at is not None
        assert (await s.get(type(user), user.id)).balance == inv.amount
    texts = [r.text for r in ctx.bot.session.requests if isinstance(r, SendMessage)]
    assert any("Payment received" in x for x in texts)
    assert any("Unmatched deposit" in x for x in texts)
    # running again: duplicates are ignored
    await watcher.tick()
    async with ctx.sessionmaker() as s:
        assert (await s.get(type(user), user.id)).balance == inv.amount


@respx.mock
async def test_watcher_failure_alert_after_15_minutes(ctx):
    respx.get(f"{TG}/v1/accounts/{TRC20_ADDR}/transactions/trc20").mock(return_value=httpx.Response(500))
    watcher = PaymentWatcher(ctx, ctx.networks["trc20"])
    delay = await watcher.tick()
    assert delay == 50.0 and watcher.failures == 1
    async with ctx.sessionmaker() as s:
        state = await s.get(WatcherState, "trc20")
        state.failing_since = utcnow() - ALERT_AFTER - timedelta(seconds=1)
        await s.commit()
    await watcher.tick()
    owner_msgs = [r.text for r in ctx.bot.session.requests if isinstance(r, SendMessage) and r.chat_id == OWNER_TG]
    assert any("watcher down" in m for m in owner_msgs)
    await watcher.tick()  # alerted only once
    owner_msgs2 = [r.text for r in ctx.bot.session.requests if isinstance(r, SendMessage) and r.chat_id == OWNER_TG]
    assert len(owner_msgs2) == len(owner_msgs)


@respx.mock
async def test_watcher_rechecks_paused_network(ctx):
    ctx.network_issues["trc20"] = "check failed"
    respx.post(f"{TG}/wallet/triggerconstantcontract").mock(
        return_value=httpx.Response(200, json={"constant_result": ["0" * 62 + "12"]})
    )
    watcher = PaymentWatcher(ctx, ctx.networks["trc20"])
    assert await watcher.tick() == 3600.0
    assert "trc20" not in ctx.networks
    ctx.networks["ton"].min_interval = 0
    ctx.network_issues["ton"] = "check failed"
    respx.get(f"{TC}/getAddressBalance").mock(return_value=httpx.Response(200, json={"ok": True, "result": "1"}))
    respx.get(f"{TC}/getTransactions").mock(return_value=httpx.Response(200, json={"ok": True, "result": []}))
    await PaymentWatcher(ctx, ctx.networks["ton"]).tick()
    assert "ton" not in ctx.network_issues


async def test_invoice_expiry_worker_notifies(ctx):
    from app.payments.invoices import InvoiceService

    async with ctx.sessionmaker() as s:
        await set_fx(s, ctx.config, "80")
        user = await create_user(s, USER_TG)
        await InvoiceService(s, ctx.config, ctx.fx, ctx.prices).create(
            user, ctx.networks["trc20"], Decimal(10), now=utcnow() - timedelta(hours=1)
        )
        await s.commit()
    await InvoiceExpiryWorker(ctx).tick()
    texts = [r.text for r in ctx.bot.session.requests if isinstance(r, SendMessage) and r.chat_id == USER_TG]
    assert any("has expired" in x for x in texts)
