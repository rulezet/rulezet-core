"""Queue the 'git_repo_metadata' job (github_repo_meta.py) — kept apart so the import code paths
import only this small helper."""


def queue_meta_refresh(urls, user_id, wait_for_repo=False, only_missing=False):
    """Queue a refresh of the host details of these Git sources (None = every source). Never raises:
    a failed queue must not break the import that calls it."""
    try:
        from app.features.jobs.jobs_core import create_job
        label = (f'Git source details — {urls[0]}' if urls and len(urls) == 1
                 else f'Git source details — {len(urls)} source(s)' if urls else 'Git source details — every source')
        return create_job(job_type='git_repo_metadata',
                          payload={'urls': list(urls) if urls else None, 'wait_for_repo': wait_for_repo,
                                   'only_missing': only_missing},
                          label=label, created_by=user_id)
    except Exception as e:
        print(f'[git] queue_meta_refresh failed: {e}')
        return None
