// No MediaRecorder upload, TURN, cloud ASR or platform audio path. A release is the sole binary send.
export function createTalk(button, say, commit, paint) {
    let live;
    const Context = window.AudioContext || window.webkitAudioContext;
    const supported = !!(
        isSecureContext &&
        Context &&
        navigator.mediaDevices?.getUserMedia &&
        window.PointerEvent
    );
    const label = (s) => {
        button.querySelector('.lq-btn__label').textContent = s;
        button.setAttribute('aria-label', s);
    };
    function cancel(reason) {
        const p = live;
        if (!p) return;
        live = null;
        clearInterval(p.loop);
        clearTimeout(p.limit);
        if (p.processor) {
            p.processor.onaudioprocess = null;
            p.processor.disconnect();
        }
        p.source?.disconnect();
        p.stream?.getTracks().forEach((t) => t.stop());
        p.ctx?.close().catch(() => {});
        p.pcm?.fill(0);
        if (p.line) {
            p.line.onmessage = p.line.onclose = p.line.onopen = null;
            p.line.close();
        }
        if (reason) say(reason);
        label('按住说话');
        paint();
    }
    const fallback = '近讲未连接，可继续使用文字';
    function open(host, nonce) {
        cancel();
        if (!supported || !/^[a-z0-9][a-z0-9.-]*\.[a-z]{2,}$/.test(host)) return say(fallback);
        const p = (live = { nonce, stage: 'connect', n: 0, seq: 0 });
        label('正在连接…');
        say('正在建立校内直连…');
        try {
            const line = (p.line = new WebSocket('wss://' + host + ':44321/classecho-near/'));
            line.onclose = () => cancel(fallback);
            line.onopen = () => line.send(nonce);
            p.limit = setTimeout(() => cancel(fallback), 2800);
            line.onmessage = (e) => {
                if (p !== live) return;
                clearTimeout(p.limit);
                if (e.data === 'ready' && p.stage === 'connect') {
                    p.stage = 'ready';
                    say('直连已就绪 · 按住再开麦');
                    label('按住说话');
                    p.limit = setTimeout(() => cancel('近讲已收起，可重新启用'), 22500);
                } else if (e.data === 'armed' && p.stage === 'arming') {
                    p.stage = 'hold';
                    p.start = p.last = performance.now();
                    say('手机在听');
                    label('松开发送');
                    p.loop = setInterval(() => {
                        const now = performance.now();
                        if (
                            now - p.last >= 750 ||
                            now - p.start >= 15000 ||
                            line.readyState !== 1 ||
                            line.bufferedAmount > 512
                        ) {
                            cancel('已超时，语音已丢弃');
                            return;
                        }
                        p.last = now;
                        line.send('hold/' + ++p.seq);
                    }, 250);
                } else if (e.data === 'received' && p.stage === 'released') {
                    cancel();
                    commit(nonce);
                } else cancel(fallback);
            };
        } catch {
            cancel(fallback);
        }
    }
    async function down(id) {
        const p = live;
        if (p?.stage !== 'ready') return;
        p.id = id;
        p.stage = 'acquire';
        say('正在打开手机话筒…');
        try {
            p.ctx = new Context();
            await p.ctx.resume();
            if (p !== live) return;
            const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 }, video: false });
            if (p !== live) {
                stream.getTracks().forEach((t) => t.stop());
                return;
            }
            p.stream = stream;
            const track = stream.getAudioTracks()[0];
            track.onended = track.onmute = () => {
                if (p === live && p.stage !== 'released') cancel('收音中断，已取消');
            };
            const step = p.ctx.sampleRate / 16000;
            if (step < 1 || step > 12) throw Error();
            p.source = p.ctx.createMediaStreamSource(stream);
            p.processor = p.ctx.createScriptProcessor(2048, 1, 1);
            p.pcm = new Int16Array(240000);
            let offset = 0;
            p.processor.onaudioprocess = (e) => {
                if (live !== p || p.stage !== 'hold') return;
                const data = e.inputBuffer.getChannelData(0);
                while (offset < data.length) {
                    if (p.n >= p.pcm.length) {
                        cancel('已到 15 秒，语音已丢弃');
                        return;
                    }
                    p.pcm[p.n++] = Math.round(Math.max(-1, Math.min(1, data[Math.floor(offset)])) * 32767);
                    offset += step;
                }
                offset -= data.length;
            };
            p.source.connect(p.processor);
            p.processor.connect(p.ctx.destination);
            p.stage = 'arming';
            p.line.send('down');
        } catch {
            if (p === live) cancel('话筒未获准或不可用，可继续发送文字');
        }
    }
    function up(id) {
        const p = live;
        if (!p || p.id !== id) return;
        const now = performance.now();
        if (
            p.stage !== 'hold' ||
            p.line.readyState !== 1 ||
            p.n < 4000 ||
            now - p.start >= 15000 ||
            now - p.last >= 750
        ) {
            cancel('未完整收音，请重新按住说话');
            return;
        }
        p.stage = 'released';
        p.id = null;
        clearInterval(p.loop);
        p.stream.getTracks().forEach((t) => t.stop());
        say('已松开，正在直传讲台…');
        try {
            p.line.send(p.pcm.subarray(0, p.n));
            p.pcm.fill(0);
            p.limit = setTimeout(() => cancel(fallback), 2200);
        } catch {
            cancel(fallback);
        }
    }
    function inside(e) {
        const r = button.getBoundingClientRect();
        return e.clientX >= r.left && e.clientX < r.right && e.clientY >= r.top && e.clientY < r.bottom;
    }
    button.onpointerdown = (e) => {
        if (e.button !== 0 || !e.isPrimary || live?.stage !== 'ready') return;
        button.setPointerCapture(e.pointerId);
        down(e.pointerId);
    };
    button.onpointermove = (e) => {
        if (live?.id === e.pointerId && !inside(e)) cancel('语音已丢弃');
    };
    button.onpointercancel = button.onlostpointercapture = (e) => {
        if (live?.id === e.pointerId) cancel('已取消');
    };
    button.onpointerup = (e) => {
        if (live?.id === e.pointerId) inside(e) ? up(e.pointerId) : cancel('已取消');
    };
    button.oncontextmenu = (e) => e.preventDefault();
    button.onkeydown = (e) => {
        if (e.key === 'Escape') cancel('已取消');
        if (e.key === ' ' || e.key === 'Enter') {
            e.preventDefault();
            if (!e.repeat) down(e.key);
        }
    };
    button.onkeyup = (e) => up(e.key);
    button.onblur = () => {
        if (live?.id != null) cancel('已取消');
    };
    return {
        open,
        cancel,
        supported,
        get active() {
            return !!live;
        },
    };
}
