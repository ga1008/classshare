import { useEffect, useMemo, useState } from 'react';

import { mountReactIslandsWhenReady } from '@/lib/mount-react-island';
import { LqButton } from '@/components/lq-presentation';
import {
  buildMessageCenterWorkspaceMessage,
  getPrimaryMessageCenterMetric,
  MESSAGE_CENTER_WORKSPACE_COMMAND_EVENT,
  MESSAGE_CENTER_WORKSPACE_EVENT,
  normalizeMessageCenterWorkspaceSnapshot,
  type MessageCenterWorkspaceSnapshot,
} from '@/lib/message-center-workspace';

function readInitialSnapshot() {
  const host = typeof document !== 'undefined' ? document.querySelector('[data-message-center-app]') : null;
  const domMode = host?.getAttribute('data-message-center-mode') || 'full';
  const fallback = {
    loadStatus: 'loading',
    mode: domMode,
    privateOpen: domMode === 'private',
    notificationsHref: host?.getAttribute('data-notifications-href') || '/profile?section=notifications#profile-message-center',
    privateHref: host?.getAttribute('data-private-href') || '/profile?section=private&tab=private_message#profile-message-center',
  };
  return normalizeMessageCenterWorkspaceSnapshot(window.__LANSHARE_MESSAGE_CENTER_WORKSPACE__ || fallback);
}

function sendWorkspaceCommand(type: string, detail: Record<string, unknown> = {}) {
  window.dispatchEvent(new CustomEvent(MESSAGE_CENTER_WORKSPACE_COMMAND_EVENT, {
    detail: { type, ...detail },
  }));
}

function formatBadge(count: number): string | undefined {
  if (!Number.isFinite(count) || count <= 0) return undefined;
  return count > 99 ? '99+' : String(Math.floor(count));
}

function MessageCenterWorkspace({ snapshot }: { snapshot: MessageCenterWorkspaceSnapshot }) {
  const notifBadge = formatBadge(snapshot.notificationUnreadTotal);
  const privateBadge = formatBadge(snapshot.privateUnreadTotal);

  // Compact icon-first strip inside the unified single-panel Private Messages rail.
  if (snapshot.privateOpen || snapshot.mode === 'private') {
    const notifTip = notifBadge ? `切换到通知（${notifBadge} 条未读）` : '切换到通知';
    return (
      <div className="lq-message-workspace lq-message-workspace--compact" data-message-center-workspace-sync>
        <div className="lq-message-workspace__actions" aria-label="消息切换与刷新">
          <LqButton
            label=""
            icon="bell"
            size="sm"
            href={snapshot.notificationsHref}
            badge={notifBadge}
            variant="ghost"
            attrs={{
              'aria-label': notifTip,
              'data-lq-tip': notifTip,
              'data-workspace-switch': 'notifications',
            }}
          />
          <LqButton
            label=""
            icon="refresh-cw"
            size="sm"
            variant="ghost"
            disabled={snapshot.loadStatus === 'loading' || snapshot.actionBusy}
            onClick={() => sendWorkspaceCommand('refresh')}
            attrs={{
              'aria-label': '刷新会话',
              'data-lq-tip': '刷新会话',
            }}
          />
        </div>
      </div>
    );
  }

  const message = buildMessageCenterWorkspaceMessage(snapshot);
  const primaryMetric = getPrimaryMessageCenterMetric(snapshot);
  const showCrossPrivateAlert = snapshot.loadStatus === 'ready'
    && !snapshot.privateOpen
    && snapshot.privateUnreadTotal > 0;

  return (
    <section className="lq-message-workspace" aria-label="消息概况" data-message-center-workspace-sync>
      <div className="lq-message-workspace__top">
        <div className="lq-message-workspace__switcher" role="navigation" aria-label="通知与私信切换">
          <div className="lq-message-workspace__actions" aria-label="消息中心快捷操作">
            <LqButton
              label="通知"
              icon="bell"
              href={snapshot.notificationsHref}
              badge={notifBadge}
              variant="prominent"
              attrs={{
                'aria-current': 'page',
                'data-workspace-switch': 'notifications',
              }}
            />
            <LqButton
              label="私信"
              icon="message-circle"
              href={snapshot.privateHref}
              badge={privateBadge}
              variant="ghost"
              attrs={{
                'data-workspace-switch': 'private',
              }}
            />
            <LqButton
              label="刷新"
              icon="refresh-cw"
              variant="ghost"
              disabled={snapshot.loadStatus === 'loading' || snapshot.actionBusy}
              onClick={() => sendWorkspaceCommand('refresh')}
            />
          </div>
        </div>

        {snapshot.loadStatus === 'ready' ? (
          <dl className="lq-message-workspace__counts">
            <div><dt>{primaryMetric.label}</dt><dd>{primaryMetric.value}</dd></div>
            <div><dt>通知未读</dt><dd data-metric-notification-unread>{snapshot.notificationUnreadTotal}</dd></div>
            <div><dt>私信未读</dt><dd data-metric-private-unread>{snapshot.privateUnreadTotal}</dd></div>
            {snapshot.blockCount > 0 ? <div><dt>黑名单</dt><dd>{snapshot.blockCount}</dd></div> : null}
          </dl>
        ) : null}
      </div>

      <p className="lq-message-workspace__status" role="status">{message}</p>

      {showCrossPrivateAlert ? (
        <div
          className="lq-alert lq-message-workspace__cross-alert"
          data-lq-status=""
          data-lq-tone-level="warning"
          data-cross-unread-alert="private"
          role="status"
        >
          <span className="lq-message-workspace__cross-copy">
            你有 <strong>{snapshot.privateUnreadTotal}</strong> 条未读私信等待回复，切换至私信即可查看。
          </span>
          <LqButton label="去查看私信" icon="message-circle" size="sm" variant="soft" href={snapshot.privateHref} />
        </div>
      ) : null}
    </section>
  );
}

function MessageCenterWorkspaceIsland() {
  const [snapshot, setSnapshot] = useState<MessageCenterWorkspaceSnapshot>(() => readInitialSnapshot());
  const normalizedSnapshot = useMemo(
    () => normalizeMessageCenterWorkspaceSnapshot(snapshot),
    [snapshot],
  );

  useEffect(() => {
    const handleChange = (event: Event) => {
      const detail = event instanceof CustomEvent ? event.detail : null;
      setSnapshot(normalizeMessageCenterWorkspaceSnapshot(detail));
    };
    window.addEventListener(MESSAGE_CENTER_WORKSPACE_EVENT, handleChange);
    setSnapshot(readInitialSnapshot());
    return () => window.removeEventListener(MESSAGE_CENTER_WORKSPACE_EVENT, handleChange);
  }, []);

  return <MessageCenterWorkspace snapshot={normalizedSnapshot} />;
}

mountReactIslandsWhenReady({
  islandName: 'message-center-workspace-sync',
  render: () => <MessageCenterWorkspaceIsland />,
  getProps: () => ({}),
});
