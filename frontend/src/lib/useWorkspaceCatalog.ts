import { useEffect, useState } from 'react'
import { asIndicator, workspaceClient } from '../api/client'
import type { CatalogResult } from '../api/contracts'

export function useWorkspaceCatalog() {
  const [live, setLive] = useState<CatalogResult | null>(null)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    workspaceClient.catalog(controller.signal).then(setLive).catch(failure => {
      if (!controller.signal.aborted) setError(failure.message)
    })
    return () => controller.abort()
  }, [])
  const local = workspaceClient.readLocalArtifacts().indicators
  return { rows: live ? live.indicators.map(row => asIndicator(row)) : local.status === 'available' ? local.data : [],
    live: Boolean(live), error, loading: !live && !error, issues: live?.issues ?? [] }
}
