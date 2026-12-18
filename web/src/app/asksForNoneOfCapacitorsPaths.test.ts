// @module-tag tree-scan
// @tier deep — a rail over the web app's tree
/** The Android app refuses every request at Capacitor's own paths (`/_capacitor_file_`,
 *  `/_capacitor_content_` and its two interceptor paths) whatever page shows, a gateway's
 *  included (`mobile/native/android/OwnerGatewayPlugin.java`, its keeper). A gateway's page that
 *  asked for one would break inside the app, so this app's sources, public files and page ask for
 *  none, and convert no file address to one (`convertFileSrc`). The shell's own pages are held to
 *  the same in the mobile suite (`mobile/test/androidOwnerGateway.test.mjs`). */
// closest: src/design/noAudioAssets.test.ts; not extended because it looks for audio files by name
//   and in one module, and this reads the text of every file for Capacitor's paths
import { describe, expect, it } from 'vitest'
import { join } from 'node:path'
import { filesUnder, readSource } from '../test/sourceTree'

const WEB = join(import.meta.dirname, '..', '..')
const SELF = join(import.meta.dirname, 'asksForNoneOfCapacitorsPaths.test.ts')

/** The files in *paths* whose text, as *read* gives it, names one of Capacitor's paths or its
 *  file-address converter. */
export function askingCapacitor(paths: readonly string[], read: (path: string) => string): string[] {
  return paths.filter((path) => /_capacitor_|convertFileSrc/i.test(read(path)))
}

describe('the web app asks for none of the paths the Android app refuses from every page', () => {
  it('its sources, public files and page name none of them', () => {
    const files = [...filesUnder(join(WEB, 'src')), ...filesUnder(join(WEB, 'public')), join(WEB, 'index.html')]
    expect(files.length, 'the scan read the web app').toBeGreaterThan(1000)
    expect(files, 'the scan read the entry, a public file and this file').toEqual(
      expect.arrayContaining([join(WEB, 'src', 'main.tsx'), join(WEB, 'public', 'claw.svg'), SELF]),
    )
    expect(askingCapacitor(files.filter((path) => path !== SELF), readSource)).toEqual([])
  })

  it('a file that asks for one, or converts a file address to one, is named', () => {
    const texts: Record<string, string> = {
      'a.ts': "fetch('/_capacitor_file_/data/x.png')",
      'b.ts': 'Capacitor.convertFileSrc(uri)',
      'c.html': '<img src="/_CAPACITOR_CONTENT_/x">',
      'd.ts': "fetch('/api/x')",
    }
    expect(askingCapacitor(Object.keys(texts), (path) => texts[path])).toEqual(['a.ts', 'b.ts', 'c.html'])
  })
})
