import type { Dispatch, SetStateAction } from 'react'
import { useOutletContext } from 'react-router'
import type { AuditDraft } from './auditDraft'

export function useAuditDraft() {
  return useOutletContext<[AuditDraft, Dispatch<SetStateAction<AuditDraft>>]>()
}
