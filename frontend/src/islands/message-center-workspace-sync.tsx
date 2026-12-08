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
  return normalizeMessageCenterWorkspaceSnapshot(window.__LANSHARE_MESSAGE_CENTER_WORKSPACE__ || { loadStatus: 'loading' });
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
  const message = buildMessageCenterWorkspaceMessage(snapshot);
  const primaryMetric = getPrimaryMessageCenterMetric(snapshot);
  const notifBadge = formatBadge(snapshot.notificationUnreadTotal);
  const privateBadge = formatBadge(snapshot.privateUnreadTotal);
  const showCrossPrivateAlert = snapshot.loadStatus === 'ready'
    && !snapshot.privateOpen
    && snapshot.privateUnreadTotal > 0;
  const showCrossNotifAlert = snapshot.loadStatus === 'ready'
    && snapshot.privateOpen
    && snapshot.notificationUnreadTotal > 0;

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
              variant={snapshot.privateOpen ? 'ghost' : 'prominent'}
              attrs={{
                'aria-current': snapshot.privateOpen ? null : 'page',
                'data-workspace-switch': 'notifications',
              }}
            />
            <LqButton
              label="私信"
              icon="message-circle"
              href={snapshot.privateHref}
              badge={privateBadge}
              variant={snapshot.privateOpen ? 'prominent' : 'ghost'}
              attrs={{
                'aria-current': snapshot.privateOpen ? 'page' : null,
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
            {snapshot.privateOpen ? (
              <LqButton
                label="输入"
                icon="pencil"
                variant="ghost"
                disabled={!snapshot.hasConversation || !snapshot.canSend}
                onClick={() => sendWorkspaceCommand('focus-composer')}
              />
            ) : null}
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

      {showCrossNotifAlert ? (
        <div
          className="lq-alert lq-message-workspace__cross-alert"
          data-lq-status=""
          data-lq-tone-level="info"
          data-cross-unread-alert="notifications"
          role="status"
        >
          <span className="lq-message-workspace__cross-copy">
            你有 <strong>{snapshot.notificationUnreadTotal}</strong> 条未读通知，切换至通知列表即可查看。
          </span>
          <LqButton label="去查看通知" icon="bell" size="sm" variant="soft" href={snapshot.notificationsHref} />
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
