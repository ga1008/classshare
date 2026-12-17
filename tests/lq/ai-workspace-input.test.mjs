import { describe, expect, it } from 'vitest';
import {
    extractClipboardFiles,
    normalizeClipboardFile,
    normalizeSendShortcut,
    resolveComposerEnterAction,
    sendShortcutMeta,
} from '../../static/js/ai_workspace_input.js';

describe('AI workspace input policy', () => {
    it('normalizes shortcut mode and exposes matching metadata', () => {
        expect(normalizeSendShortcut('enter')).toBe('enter');
        expect(normalizeSendShortcut('shift_enter')).toBe('shift_enter');
        expect(normalizeSendShortcut('unknown')).toBe('enter');
        expect(sendShortcutMeta('enter').enterKeyHint).toBe('send');
        expect(sendShortcutMeta('shift_enter').enterKeyHint).toBe('enter');
    });

    it('resolves Enter and Shift+Enter in both shortcut modes while guarding IME and modifiers', () => {
        const keyEvent = (overrides = {}) => ({
            key: 'Enter',
            shiftKey: false,
            ctrlKey: false,
            metaKey: false,
            altKey: false,
            defaultPrevented: false,
            isComposing: false,
            keyCode: 13,
            timeStamp: 1000,
            ...overrides,
        });

        expect(resolveComposerEnterAction(keyEvent(), 'enter')).toBe('send');
        expect(resolveComposerEnterAction(keyEvent({ shiftKey: true }), 'enter')).toBe('newline');

        expect(resolveComposerEnterAction(keyEvent(), 'shift_enter')).toBe('newline');
        expect(resolveComposerEnterAction(keyEvent({ shiftKey: true }), 'shift_enter')).toBe('send');

        // IME safety: standard isComposing, legacy keyCode 229, tracked composing, Safari 50ms window
        expect(resolveComposerEnterAction(keyEvent({ isComposing: true }), 'enter')).toBeNull();
        expect(resolveComposerEnterAction(keyEvent({ keyCode: 229 }), 'enter')).toBeNull();
        expect(resolveComposerEnterAction(keyEvent(), 'enter', { composing: true })).toBeNull();
        expect(resolveComposerEnterAction(keyEvent({ timeStamp: 1020 }), 'enter', { lastCompositionEndAt: 1000 })).toBeNull();
        expect(resolveComposerEnterAction(keyEvent({ timeStamp: 1080 }), 'enter', { lastCompositionEndAt: 1000 })).toBe('send');

        // Modifiers and non-Enter keys do not trigger
        expect(resolveComposerEnterAction(keyEvent({ ctrlKey: true }), 'enter')).toBeNull();
        expect(resolveComposerEnterAction(keyEvent({ metaKey: true }), 'shift_enter')).toBeNull();
        expect(resolveComposerEnterAction(keyEvent({ altKey: true }), 'enter')).toBeNull();
        expect(resolveComposerEnterAction(keyEvent({ key: 'a' }), 'enter')).toBeNull();
        expect(resolveComposerEnterAction(keyEvent({ defaultPrevented: true }), 'enter')).toBeNull();
    });

    it('extracts deduplicated clipboard files and renames generic screenshot images', () => {
        const rawShot = new File(['png-bytes'], 'image.png', { type: 'image/png', lastModified: 100 });
        const namedPdf = new File(['pdf-bytes'], 'syllabus.pdf', { type: 'application/pdf', lastModified: 200 });
        const clipboardData = {
            items: [
                { kind: 'file', getAsFile: () => rawShot },
                { kind: 'file', getAsFile: () => rawShot },
                { kind: 'string', getAsFile: () => null },
                { kind: 'file', getAsFile: () => namedPdf },
            ],
            files: [rawShot, namedPdf],
        };

        const extracted = extractClipboardFiles(clipboardData);
        expect(extracted).toHaveLength(2);
        expect(extracted[0].name).toMatch(/^剪贴板图片-\d{6}\.png$/);
        expect(extracted[0].type).toBe('image/png');
        expect(extracted[1].name).toBe('syllabus.pdf');

        // Falls back to clipboardData.files when items is absent
        const fallback = extractClipboardFiles({ files: [new File(['img'], '', { type: 'image/webp' })] });
        expect(fallback).toHaveLength(1);
        expect(fallback[0].name).toMatch(/^剪贴板图片-\d{6}\.webp$/);

        // Sequential screenshots get distinct suffixes
        const second = normalizeClipboardFile(new File(['png2'], 'image.png', { type: 'image/png' }), 1);
        expect(second.name).toMatch(/^剪贴板图片-\d{6}-2\.png$/);
    });
});
