import { History, Package, Monitor, Globe } from 'lucide-react'
import { DashboardLiveProvider } from './DashboardLive'
import { AgentDay } from './agents/AgentDay'
import { Section } from './Section'
import { DiscoverBand } from './widgets/Discover'
import { PinnedArtifacts } from './widgets/PinnedArtifacts'
import { DesktopLiveView, useDesktopLive } from './widgets/DesktopLiveView'
import { BrowseMirror, useBrowseLive } from './widgets/BrowseMirror'
import { ScheduleWidget } from './widgets/ScheduleWidget'
import { EntranceGroup, EntranceRegion } from '../../ui/motion'
import { SurfaceOverlay } from '../../ui/surfaces/SurfaceOverlay'
import { WidgetBoundary } from '../../app/ErrorBoundary'
import type { RouteProps } from '../../app/useQueryState'
import { PinnedTiles } from './PinnedTiles'

/** Home's Overview (`#/dashboard`, `Home.tsx`): what a person comes to look at rather than to
 *  answer. What waits on your answer is Needs you's (`#/mission-control`); what runs and what
 *  finished show in "Your agents today", where the band names every live run, and your chats in
 *  the sidebar. Here: your agents' day, the tiles and pins you keep on Home, the desktop and browser
 *  live views (while the agent drives the desktop, or a browse runs, and only then), Discover,
 *  recent activity, and your own overlays last. Tasks are what agents keep their goals in, and have
 *  their own page (All tasks, and each project's): Home shows the agents, not their tasks.
 *
 *  Boundary-less bands under hairline section labels: content owns the space, chrome doesn't. */
export function HomeOverview(route: RouteProps) {
  const desktop = useDesktopLive()
  const browse = useBrowseLive()
  return (
    <DashboardLiveProvider>
      {/* The column is the Overview's ENTRANCE GROUP: its bands arrive together rather than as
          widgets landing one by one. It sits above every band's own loading state on purpose (the
          replay rule in `ui/motion/Entrance`), so a band's data landing re-renders inside a
          mounted group instead of remounting it and re-running the entrance. */}
      <EntranceGroup className="mx-auto flex w-full flex-col gap-2xl px-l py-xl">
        {/* Every band renders inside a boundary (in `Section`), so a widget that throws shows
            "Couldn't show …" with Retry in its place and the other bands keep working. */}
        {/* `min-w-0` on each region: the region is the column's flex item, and a flex item
            defaults to `min-width: auto`, which would let a long widget line push the column wider
            than the content width instead of truncating. */}

        {/* Your agents today: a row per agent on the hours around now, what each did, does, asks
            and runs next. It holds its own heading, which carries its filter. */}
        <EntranceRegion className="min-w-0">
          <AgentDay />
        </EntranceRegion>

        {/* Your widgets: the tiles and pins you keep on Home. A pin is a slug in a list that THIS
            component renders. */}
        <EntranceRegion className="min-w-0">
          <Section label="Your widgets" icon={Package}>
            {/* The tiles you keep on Home, above the pins: each renders nothing when it holds nothing. */}
            <WidgetBoundary what="your pinned tiles"><PinnedTiles /></WidgetBoundary>
            <PinnedArtifacts {...route} />
          </Section>
        </EntranceRegion>

        {/* Desktop live view: what the agent is doing on this desktop, while it is doing it — the
            walked window, the fake cursor and the attempt feed. Observation only. Not drawn at all
            while nothing drives the desktop: the gateway says when it does (`useDesktopLive`). */}
        {desktop.live && desktop.view && (
          <EntranceRegion className="min-w-0">
            <Section label="Desktop live view" icon={Monitor}>
              <DesktopLiveView view={desktop.view} />
            </Section>
          </EntranceRegion>
        )}

        {/* Browse live view: watch an unattended browse step by step while it runs, and only then.
            A grant it asks for is answered on Needs you, beside every other ask; the switch that
            stops all unattended browsing is in Settings › Security › Guardrails. */}
        {browse.live && (
          <EntranceRegion className="min-w-0">
            <Section label="Browse live view" icon={Globe}>
              <BrowseMirror steps={browse.steps} />
            </Section>
          </EntranceRegion>
        )}

        {/* Discover: a curated spotlight of the parts of PersonalClaw you haven't tried yet, each a
            deep link, until you have: then it leaves Home (`DiscoverBand`). The full grouped list is
            the Discover hub (the widget's "See all"). */}
        {/* `empty:hidden`: a band that left draws nothing, so its region takes no gap in the column. */}
        <EntranceRegion className="min-w-0 empty:hidden">
          <DiscoverBand {...route} />
        </EntranceRegion>

        <EntranceRegion className="min-w-0">
          <Section label="Recent activity" icon={History}>
            <ScheduleWidget {...route} />
          </Section>
        </EntranceRegion>

        {/* Your own overlays on Home, last; safe mode still drops them. */}
        <SurfaceOverlay surface="dashboard" />
      </EntranceGroup>
    </DashboardLiveProvider>
  )
}
