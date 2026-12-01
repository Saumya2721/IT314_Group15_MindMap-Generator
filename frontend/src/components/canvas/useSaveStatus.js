import { useCallback, useEffect, useRef, useState } from 'react'

/** Autosave state machine for the editor header (S2-FE5 / US-08). */
export const SAVE_STATUS = {
  SAVING: 'saving',
  SAVED: 'saved',
  ERROR: 'error',
}

export const SAVE_AUTOSAVE_DEBOUNCE_MS = 300

/**
 * useSaveStatus — manages the autosave indicator states for the editor
 * header: 'Saving...', 'Saved', or 'Save failed (Retry)'.
 *
 * - scheduleSave() triggers a debounced autosave (default 300ms).
 * - flushSave() cancels any pending debounce and runs the save immediately.
 * - retry() re-runs the last save immediately after a failure.
 *
 * The save is invoked through a ref so callers can pass a fresh callback and
 * always see the latest state (title / viewport) without re-creating the timer.
 */
export function useSaveStatus(saveFn, { debounceMs = SAVE_AUTOSAVE_DEBOUNCE_MS } = {}) {
  const [status, setStatus] = useState(SAVE_STATUS.SAVED)
  const [error, setError] = useState(null)
  const statusRef = useRef(status)
  statusRef.current = status
  const pendingTimerRef = useRef(null)
  const activeSavePromiseRef = useRef(null)
  const rerunRequestedRef = useRef(false)
  const saveFnRef = useRef(saveFn)

  useEffect(() => {
    saveFnRef.current = saveFn
  }, [saveFn])

  const clearPendingTimer = useCallback(() => {
    if (pendingTimerRef.current) {
      clearTimeout(pendingTimerRef.current)
      pendingTimerRef.current = null
    }
  }, [])

  const runSave = useCallback(() => {
    clearPendingTimer()

    if (activeSavePromiseRef.current) {
      // Queue one follow-up pass on the shared promise so callers (Save/Retry/Back)
      // await both the in-flight request and the latest edits with its updated version.
      rerunRequestedRef.current = true
      statusRef.current = SAVE_STATUS.SAVING
      setStatus(SAVE_STATUS.SAVING)
      return activeSavePromiseRef.current
    }

    const executeLoop = async () => {
      let lastResult
      statusRef.current = SAVE_STATUS.SAVING
      setStatus(SAVE_STATUS.SAVING)

      try {
        do {
          rerunRequestedRef.current = false
          const result = await saveFnRef.current()
          lastResult = { ok: true, result }
        } while (rerunRequestedRef.current)

        statusRef.current = SAVE_STATUS.SAVED
        setStatus(SAVE_STATUS.SAVED)
        setError(null)
        return lastResult
      } catch (err) {
        rerunRequestedRef.current = false
        statusRef.current = SAVE_STATUS.ERROR
        setStatus(SAVE_STATUS.ERROR)
        setError(err)
        return { ok: false, err }
      } finally {
        activeSavePromiseRef.current = null
      }
    }

    const promise = executeLoop()
    activeSavePromiseRef.current = promise
    return promise
  }, [clearPendingTimer])

  const scheduleSave = useCallback(() => {
    clearPendingTimer()
    statusRef.current = SAVE_STATUS.SAVING
    setStatus(SAVE_STATUS.SAVING)
    pendingTimerRef.current = setTimeout(() => {
      pendingTimerRef.current = null
      void runSave()
    }, debounceMs)
  }, [clearPendingTimer, debounceMs, runSave])

  const hasPendingSave = useCallback(
    () =>
      pendingTimerRef.current !== null ||
      activeSavePromiseRef.current !== null ||
      rerunRequestedRef.current ||
      statusRef.current === SAVE_STATUS.SAVING ||
      statusRef.current === SAVE_STATUS.ERROR,
    [],
  )

  const flushSave = useCallback(() => {
    clearPendingTimer()
    return runSave()
  }, [clearPendingTimer, runSave])

  const retry = useCallback(() => {
    clearPendingTimer()
    return runSave()
  }, [clearPendingTimer, runSave])

  useEffect(
    () => () => {
      clearPendingTimer()
    },
    [clearPendingTimer],
  )

  return { status, error, scheduleSave, flushSave, retry, runSave, hasPendingSave }
}

export default useSaveStatus
