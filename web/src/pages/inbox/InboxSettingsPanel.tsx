import { useEffect, useState } from 'react'
import { api, type InboxSettings } from '../../lib/api'
import { Loading, LoadError } from '../../ui/ListScaffold'
import { InlineError } from '../../ui/InlineError'
import { Row, Toggle, SavedToast, StrListField } from '../settings/settingsUI'
import { useQuery } from '../../lib/data'
import { storedChannels, watchedChannelReaders, watchedChannelsHint } from './watchedChannels'
import { FieldError, NumberField } from '../../ui/forms'
import { notify } from '../../app/appSdk'
import { TextLink } from '../../ui/TextLink'

/** Inbox settings → GET/PUT /api/inbox/settings (alert keywords, name-mention
 *  alerts, auto-cleanup, retention). Lives in the Inbox SidePanel. */
export function InboxSettingsPanel() {
  const [s, setS] = useState<InboxSettings | null>(null)
  const [saved, setSaved] = useState(false)
  // The engagement-ranking + poll-sources flags live in config.json (InboxConfig),
  // NOT the inbox entity-settings store the rest of this panel uses — so they're
  // read/written via the config PATCH (the ONE place the runtime reads them),
  // never the entity store (which would be a silent no-op toggle).
  // `null` = not read yet, which is why both switches below are disabled until the config
  // resolves. A failed read leaves them `null` too — see `loadConfig`.
  const [engagementOn, setEngagementOn] = useState<boolean | null>(null)
  const [sourcesOn, setSourcesOn] = useState<boolean | null>(null)
  // `inbox.watched_channels` as stored; `null` until read (an unread list is not an empty one).
  const [channels, setChannels] = useState<string[] | null>(null)
  const [cfgErr, setCfgErr] = useState('')
  // Which polled sources read those channels: the list is shown, named by them, only while one is.
  const { data: sourceList, error: sourcesErr } = useQuery('inbox:providers', () => api.inboxProviders(), { persist: false })
  const channelReaders = watchedChannelReaders(sourceList)

  // `setS(null)` on failure left `!s` true, and the gate below rendered `<Loading />` FOREVER. Capture the
  // rejection instead so the drawer can say what happened; `load` lets the user retry without reopening.
  const [loadErr, setLoadErr] = useState<unknown>(null)
  const load = () => api.inboxSettings().then((v) => { setS(v); setLoadErr(null) }).catch(setLoadErr)
  useEffect(() => { load() }, [])
  // 🔴 #532 row 19: this catch used to `setEngagementOn(false); setSourcesOn(false)`, and in this
  // component `false` means "read, and the setting is off" while `null` means "not read yet". So a
  // failed `GET /api/config` rendered two live OFF switches with no failure anywhere on screen —
  // the panel asserting a configuration it had never read, on the two flags that decide whether the
  // inbox collects anything at all. The rejection is recorded instead: both flags stay `null` (so
  // both switches stay disabled) and the band below says what happened, with a retry.
  const loadConfig = () => api.personalclawConfig()
    .then((c) => {
      setEngagementOn(Boolean(c?.inbox?.engagement_ranking_enabled))
      setSourcesOn(Boolean(c?.inbox?.enabled))
      setChannels(storedChannels(c?.inbox?.watched_channels))
      setCfgErr('')
    })
    .catch((e) => setCfgErr(String((e as Error)?.message || e)))
  useEffect(() => { loadConfig() }, [])

  const patch = (p: Partial<InboxSettings>) => {
    // Roll back on refusal (#624): notifying alone still left the field showing a
    // value the server had REFUSED (-5 read as saved until the next reload). Same
    // pre-patch rollback as `setEngagement` below and `VoicePanel.saveSettings` —
    // keeping a refused value is the one unsanctioned shape
    // (`settingsWriteReported` doctrine).
    const prev = s
    setS((cur) => cur && { ...cur, ...p })
    // The drawer copy of the settings panel — same optimistic-then-silent shape, same fix, so the two
    // copies stay in parity (`settings/inboxSettingsParity.test.ts` guards their fields).
    api.saveInboxSettings(p)
      .then(() => { setSaved(true); setTimeout(() => setSaved(false), 1600) })
      .catch((e) => {
        setS(prev)
        notify(`Couldn't save your inbox settings: ${String((e as Error)?.message || e)}`, 'error')
      })
  }

  const setEngagement = (v: boolean) => {
    setEngagementOn(v)
    api.patchConfig('inbox.engagement_ranking_enabled', v)
      .then(() => { setSaved(true); setTimeout(() => setSaved(false), 1600) })
      .catch(() => setEngagementOn(!v))  // revert the optimistic flip on failure
  }

  // The inbox reads this switch at every poll, so the next one follows it: nothing to restart.
  // A refused save reverts the switch AND says why.
  const setSources = (v: boolean) => {
    setSourcesOn(v)
    api.patchConfig('inbox.enabled', v)
      .then(() => { setSaved(true); setTimeout(() => setSaved(false), 1600) })
      .catch((e) => { setSourcesOn(!v); notify(`Couldn't change that: ${String((e as Error)?.message || e)}`, 'error') })
  }

  // One channel in or out per write, never this panel's copy of the list (`StrListField`); the
  // chips then show the list as stored. A refused id keeps the list as it was and says why.
  const editChannels = (_key: string, next: string[], onSaved: () => void) => {
    api.saveListEdits('inbox.watched_channels', channels ?? [], next)
      .then((stored) => { setChannels(stored); onSaved() })
      .catch((e) => notify(`Couldn't change the channels to read: ${String((e as Error)?.message || e)}`, 'error'))
  }

  if (!s && loadErr) return <LoadError what="inbox settings" error={loadErr} onRetry={load} />
  if (!s) return <Loading what="inbox settings" />
  return (
    <div className="flex flex-col gap-l">
      <div className="flex justify-end"><SavedToast show={saved} /></div>

      {cfgErr && (
        <InlineError icon onRetry={loadConfig}>Couldn't read your inbox configuration: {cfgErr}</InlineError>
      )}

      <Row label="Poll the drop folder"
        hint="Collects JSON files a program drops in the inbox folder. Anything on this computer can write there, so leave it off unless you use it.">
        <Toggle on={!!sourcesOn} onChange={setSources} label="Poll the drop folder"
          disabled={sourcesOn === null} />
      </Row>

      {sourcesErr ? (
        <FieldError>Couldn't read the inbox sources, so the channels they read can't be shown: {String((sourcesErr as Error)?.message || sourcesErr)}</FieldError>
      ) : channels !== null && channelReaders.length > 0 && (
        <StrListField label="Channels to read" hint={watchedChannelsHint(channelReaders)}
          cfg={{ watched_channels: channels }} field="watched_channels" editList={editChannels}
          placeholder="Add a channel id…" />
      )}

      <Row label="Engagement ranking"
        hint="Puts senders you engage with first. Off: newest first.">
        <Toggle on={!!engagementOn} onChange={setEngagement} label="Engagement ranking"
          disabled={engagementOn === null} />
      </Row>

      {/* Keyword and name-mention alerts are a `conditions` block on any notification rule, set
          under Settings › Notifications › Per-kind delivery: this panel points there. */}
      <Row label="Keyword alerts" hint="Set per kind, under Per-kind delivery.">
        <TextLink href="#/settings/notifications" ink="emphasis" size="sm">Open Per-kind delivery</TextLink>
      </Row>

      <Row label="Clean up old items">
        <Toggle on={s.auto_cleanup_enabled} onChange={(v) => patch({ auto_cleanup_enabled: v })} label="Clean up old items" />
      </Row>

      {s.auto_cleanup_enabled && (
        <Row label="Keep items for">
          <div className="flex items-center gap-s">
            <NumberField value={s.retention_days} min={1} max={3650} step={1} onChange={(v) => patch({ retention_days: v })} width="w-20" ariaLabel="Days to keep items" />
            <span data-type="caption" className="text-on-surface-low">days</span>
          </div>
        </Row>
      )}
    </div>
  )
}
