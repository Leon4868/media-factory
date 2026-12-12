"""Media Factory 统一发布器（publish 模块）。

读取 workspace/03_ready/<job_id>/meta.json，按 targets 分发到 YouTube / 国内平台，
发布完成后把 job 目录归档到 workspace/04_published/ 并追加 publish_log.jsonl。
"""

__version__ = "0.1.0"
