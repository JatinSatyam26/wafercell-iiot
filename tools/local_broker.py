#!/usr/bin/env python3
# Copyright (c) 2026 Jatin Satyam
# SPDX-License-Identifier: Apache-2.0
"""
A local MQTT broker for offline development and tests (amqtt, MQTT 3.1.1,
127.0.0.1 only, no TLS, anonymous). The project's real broker is EMQX Cloud
(MQTT 5 over TLS); this one only lets the edge, the ingestor and the tools run
with no Internet and no account.

    python tools/local_broker.py            # 127.0.0.1:1883
"""
import argparse
import asyncio
import logging


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--port', type=int, default=1883)
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger('amqtt').setLevel(logging.ERROR)
    from amqtt.broker import Broker
    cfg = {'listeners': {'default': {'type': 'tcp', 'bind': f'127.0.0.1:{a.port}'}},
           'plugins': {'amqtt.plugins.authentication.AnonymousAuthPlugin': {'allow_anonymous': True}}}

    async def run():
        broker = Broker(cfg)
        await broker.start()
        print(f'local MQTT 3.1.1 broker on 127.0.0.1:{a.port} (Ctrl+C to stop)', flush=True)
        await asyncio.Event().wait()

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
