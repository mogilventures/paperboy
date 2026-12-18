import asyncio
import signal
import sys
from typing import Set, Optional
import logfire
from contextlib import asynccontextmanager


class GracefulShutdown:
    def __init__(self, timeout: int = 30):
        self.shutdown_event = asyncio.Event()
        self.active_requests: Set[str] = set()
        self.lock = asyncio.Lock()
        self.timeout = timeout
        self._shutdown_tasks: list = []
        
        logfire.info("GracefulShutdown handler initialized with timeout: {timeout}s", timeout=timeout)
    
    def setup_signal_handlers(self) -> None:
        loop = asyncio.get_event_loop()
        
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(
                sig,
                lambda s=sig: asyncio.create_task(self._signal_handler(s))
            )
        
        logfire.info("Signal handlers registered for graceful shutdown")
    
    async def _signal_handler(self, sig: signal.Signals) -> None:
        logfire.info("Received signal {signal}, initiating graceful shutdown", signal=sig.name)
        self.initiate_shutdown()

    def initiate_shutdown(self) -> None:
        self.shutdown_event.set()
    
    @asynccontextmanager
    async def track_request(self, request_id: str):
        async with self.lock:
            self.active_requests.add(request_id)
            logfire.debug("Request {id} started, active: {count}", 
                        id=request_id, count=len(self.active_requests))
        
        try:
            yield
        finally:
            async with self.lock:
                self.active_requests.discard(request_id)
                logfire.debug("Request {id} completed, active: {count}", 
                            id=request_id, count=len(self.active_requests))
    
    async def wait_for_shutdown(self) -> None:
        await self.shutdown_event.wait()
        
        logfire.info("Shutdown initiated, waiting for {count} active requests", 
                   count=len(self.active_requests))
        
        start_time = asyncio.get_event_loop().time()
        
        while self.active_requests and (asyncio.get_event_loop().time() - start_time) < self.timeout:
            async with self.lock:
                if not self.active_requests:
                    break
                active_count = len(self.active_requests)
            
            logfire.info("Waiting for {count} active requests to complete", count=active_count)
            await asyncio.sleep(0.5)
        
        if self.active_requests:
            logfire.warn("Shutdown timeout reached with {count} active requests", 
                       count=len(self.active_requests))
        else:
            logfire.info("All requests completed, proceeding with shutdown")
        
        await self._run_shutdown_tasks()
    
    def register_shutdown_task(self, task) -> None:
        self._shutdown_tasks.append(task)
    
    async def _run_shutdown_tasks(self) -> None:
        if not self._shutdown_tasks:
            return
        
        logfire.info("Running {count} shutdown tasks", count=len(self._shutdown_tasks))
        
        tasks = [asyncio.create_task(task()) for task in self._shutdown_tasks]
        
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True),
                timeout=10
            )
        except asyncio.TimeoutError:
            logfire.error("Shutdown tasks timed out")
        
        logfire.info("Shutdown tasks completed")
    
    def is_shutting_down(self) -> bool:
        return self.shutdown_event.is_set()


class RequestTracker:
    def __init__(self, shutdown_handler: GracefulShutdown):
        self.shutdown_handler = shutdown_handler
    
    async def __call__(self, request, call_next):
        import uuid
        request_id = str(uuid.uuid4())
        
        if request.url.path in ['/health', '/digest-status/health']:
            return await call_next(request)
        
        async with self.shutdown_handler.track_request(request_id):
            response = await call_next(request)
            response.headers['X-Request-ID'] = request_id
            return response
