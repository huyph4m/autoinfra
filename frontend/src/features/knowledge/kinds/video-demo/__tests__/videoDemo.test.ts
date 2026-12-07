import { describe, expect, it } from 'vitest'
import { discoverKnowledgeKinds, getKnowledgeKindModule } from '../../registry'
import videoDemoKind from '../register'
import {
  MAX_CHAPTER_SECONDS,
  activeChapterIndexForTime,
  applyVideoDescriptionToolbar,
  formatChapterTimestamp,
  hydrateEditableVideoDemo,
  parseChapterTimestamp,
  removeChapterAt,
  serializeEditableVideoDemo,
  tryAppendChapter,
  tryEditChapterAt,
  validateChapterSequence,
} from '../videoDemoModel'

describe('T84 Video Demo kind registration, chapter ordering & seek model', () => {
  it('auto-discovers kinds/video-demo/register.ts with draft support and view/edit rights', () => {
    expect(videoDemoKind.kind).toBe('video_demo')
    expect(videoDemoKind.badgeLabel).toBe('VIDEO DEMO')
    expect(videoDemoKind.createMode).toBe('draft')
    expect(videoDemoKind.supportsDraft).toBe(true)
    expect(videoDemoKind.supportedRights).toEqual(['view', 'edit'])

    const discovered = getKnowledgeKindModule('video_demo', discoverKnowledgeKinds())
    expect(discovered.isFallback).toBeUndefined()
    expect(discovered.card).toBe(videoDemoKind.card)
    expect(discovered.reader).toBe(videoDemoKind.reader)
    expect(discovered.editor).toBe(videoDemoKind.editor)
  })

  it('parses and formats chapter timestamps in seconds, MM:SS, and HH:MM:SS', () => {
    expect(formatChapterTimestamp(0)).toBe('0:00')
    expect(formatChapterTimestamp(5)).toBe('0:05')
    expect(formatChapterTimestamp(75)).toBe('1:15')
    expect(formatChapterTimestamp(3661)).toBe('1:01:01')

    expect(parseChapterTimestamp('0')).toEqual({ ok: true, seconds: 0 })
    expect(parseChapterTimestamp('0:00')).toEqual({ ok: true, seconds: 0 })
    expect(parseChapterTimestamp('12:40')).toEqual({ ok: true, seconds: 760 })
    expect(parseChapterTimestamp('01:02:03')).toEqual({ ok: true, seconds: 3723 })

    expect(parseChapterTimestamp('')).toMatchObject({ ok: false, code: 'timestamp_invalid' })
    expect(parseChapterTimestamp('1:60')).toMatchObject({ ok: false, code: 'timestamp_invalid' })
    expect(parseChapterTimestamp('-5')).toMatchObject({ ok: false, code: 'timestamp_invalid' })
    expect(parseChapterTimestamp(String(MAX_CHAPTER_SECONDS + 1))).toMatchObject({
      ok: false,
      code: 'timestamp_out_of_range',
    })
  })

  it('keeps chapters in strictly increasing time order and refuses equal or out-of-order timestamps (T84 c5)', () => {
    const first = tryAppendChapter([], 'Lab Setup', '0:00')
    expect(first.ok).toBe(true)
    if (!first.ok) return

    const second = tryAppendChapter(first.chapters, 'Traffic Capture', '0:45')
    expect(second.ok).toBe(true)
    if (!second.ok) return

    // Equal timestamp refused with `chapters_not_increasing`
    const equalAttempt = tryAppendChapter(second.chapters, 'Duplicate Time', '0:45')
    expect(equalAttempt).toMatchObject({
      ok: false,
      field: 'timestamp',
      code: 'chapters_not_increasing',
    })

    // Earlier timestamp refused with `chapters_not_increasing`
    const earlierAttempt = tryAppendChapter(second.chapters, 'Earlier Time', '0:15')
    expect(earlierAttempt).toMatchObject({
      ok: false,
      field: 'timestamp',
      code: 'chapters_not_increasing',
    })

    // Blank title refused with `chapter_title_blank`
    const blankTitle = tryAppendChapter(second.chapters, '   ', '1:30')
    expect(blankTitle).toMatchObject({
      ok: false,
      field: 'title',
      code: 'chapter_title_blank',
    })

    const third = tryAppendChapter(second.chapters, 'Alert Triage', '2:10')
    expect(third.ok).toBe(true)
    if (!third.ok) return

    expect(validateChapterSequence(third.chapters)).toEqual({ ok: true })

    // Editing row 1 (`0:45`) to `2:30` (>= row 2 `2:10`) is refused
    const badRowEditAfter = tryEditChapterAt(third.chapters, 1, 'Traffic Capture', '2:30')
    expect(badRowEditAfter).toMatchObject({
      ok: false,
      field: 'timestamp',
      code: 'chapters_not_increasing',
    })

    // Editing row 1 (`0:45`) to `0:00` (<= row 0 `0:00`) is refused
    const badRowEditBefore = tryEditChapterAt(third.chapters, 1, 'Traffic Capture', '0:00')
    expect(badRowEditBefore).toMatchObject({
      ok: false,
      field: 'timestamp',
      code: 'chapters_not_increasing',
    })

    // Valid edit within `(0:00, 2:10)` succeeds
    const validEdit = tryEditChapterAt(third.chapters, 1, 'Packet Inspection', '1:05')
    expect(validEdit).toEqual({
      ok: true,
      chapters: [
        { title: 'Lab Setup', timestamp_seconds: 0 },
        { title: 'Packet Inspection', timestamp_seconds: 65 },
        { title: 'Alert Triage', timestamp_seconds: 130 },
      ],
    })

    const afterRemove = removeChapterAt(third.chapters, 1)
    expect(afterRemove).toEqual([
      { title: 'Lab Setup', timestamp_seconds: 0 },
      { title: 'Alert Triage', timestamp_seconds: 130 },
    ])
  })

  it('tracks active chapter index for player playback & seeking and round-trips video_demo payloads', () => {
    const chapters = [
      { title: 'Intro', timestamp_seconds: 0 },
      { title: 'Exploit Block', timestamp_seconds: 1 },
      { title: 'Forensics', timestamp_seconds: 3 },
    ]
    expect(activeChapterIndexForTime(chapters, 0)).toBe(0)
    expect(activeChapterIndexForTime(chapters, 0.8)).toBe(0)
    expect(activeChapterIndexForTime(chapters, 1)).toBe(1)
    expect(activeChapterIndexForTime(chapters, 2.9)).toBe(1)
    expect(activeChapterIndexForTime(chapters, 3)).toBe(2)

    const linkState = hydrateEditableVideoDemo({
      video: { kind: 'link', url: 'https://videos.example.org/edr-demo', asset_id: null },
      poster_asset_id: 'ast_000050',
      description: 'Walkthrough notes',
      chapters,
    })
    expect(linkState.videoMode).toBe('link')
    expect(serializeEditableVideoDemo(linkState)).toEqual({
      video: { kind: 'link', url: 'https://videos.example.org/edr-demo', asset_id: null },
      poster_asset_id: 'ast_000050',
      description: 'Walkthrough notes',
      chapters,
    })

    const formatted = applyVideoDescriptionToolbar('Summary', 7, 7, 'heading')
    expect(formatted.text).toBe('Summary\n## Walkthrough section')
  })
})
