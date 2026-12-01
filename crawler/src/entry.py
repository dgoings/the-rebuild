"""The daily market crawl on Cloudflare: a cron trigger starts the MarketCrawl Workflow, which runs rebuild/crawler.py's
phases as separate, retried steps against D1. Secrets: SEEDS (comma-separated league ids to crawl from) and SITE (the
site's origin, for /data/players.json and /data/snapshot_index.json). Neither is in the repo."""
import datetime as dt

from workers import Response, WorkerEntrypoint, WorkflowEntrypoint

import d1io
from rebuild import crawler

STEP = {"retries": {"limit": 3, "delay": "1 minute", "backoff": "exponential"}, "timeout": "2 hours"}


def _now():
    return dt.datetime.now(dt.timezone.utc)


class MarketCrawl(WorkflowEntrypoint):
    async def run(self, event, step):
        env = self.env
        seeds = d1io.seeds(getattr(env, "SEEDS", None))
        site = str(getattr(env, "SITE", "") or "")

        def io():
            return d1io.D1IO(env, site)

        @step.do("refresh", config=STEP)
        async def refresh():
            return await crawler.refresh(io(), _now())

        await refresh()

        @step.do("discovery due")
        async def due():
            return await crawler.discovery_due(io(), _now())

        if seeds and await due():
            def discover_step(k, seed, scope):
                @step.do(f"discover seed {k + 1} {scope}", config=STEP)
                async def discover():
                    return await crawler.discover(io(), seed, scope, _now())
                return discover

            for k, seed in enumerate(seeds):
                for scope in ("format", "all"):
                    await discover_step(k, seed, scope)()

            @step.do("mark discovered")
            async def mark():
                await crawler.mark_discovered(io(), _now())
                return True

            await mark()

        @step.do("prices now", config=STEP)
        async def prices():
            await crawler.reprice_now(io(), _now())
            return True

        await prices()

        @step.do("lists", config=STEP)
        async def lists():
            await crawler.compute_lists(io(), _now())
            return True

        await lists()


class Default(WorkerEntrypoint):
    async def scheduled(self, controller, env, ctx):
        await self.env.MARKET_CRAWL.create()

    async def fetch(self, request):
        return Response("Not found", status=404)
