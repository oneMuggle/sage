/**
 * 导航/命令/知识库视图 i18n 词典一致性守卫（2026-12-15，UI 优化批次 2 / P1-14）。
 *
 * 保证侧栏导航、命令面板与 Knowledge 视图标题的词典 key 在 zh 与 en
 * 均存在非空翻译，且 en 未回落为 key 名；同时校验 commandItems 每条命令
 * 都挂上了可翻译的 labelKey（操作命令另有 descriptionKey）。
 */
import { describe, expect, it } from 'vitest';

import { translations } from '../shared/lib/i18n/translations';
import { actionCommands, navCommands } from '../widgets/command/commandItems';

describe('导航/命令 i18n 词典', () => {
  it('侧栏/命令面板/Knowledge 前缀下的全部 key 在 zh 与 en 均有非空翻译且 en 不回落 key 名', () => {
    const prefixes = [
      'sidebar.nav.',
      'sidebar.group.',
      'commandPalette.',
      'knowledge.',
      'welcome.',
      'chat.empty.',
    ];
    const keys = (Object.keys(translations.zh) as Array<keyof typeof translations.zh>).filter(
      (key) => prefixes.some((prefix) => key.startsWith(prefix)),
    );
    expect(keys.length).toBeGreaterThan(40);
    for (const key of keys) {
      expect(translations.zh[key], key).toBeTruthy();
      expect(translations.en[key], key).toBeTruthy();
      expect(translations.en[key], key).not.toBe(key);
    }
  });

  it('commandItems 每条命令都带可翻译 labelKey（及操作命令 descriptionKey）', () => {
    for (const item of navCommands) {
      expect(translations.zh[item.labelKey], item.path).toBeTruthy();
      expect(translations.en[item.labelKey], item.path).toBeTruthy();
      expect(translations.en[item.labelKey], item.path).not.toBe(item.labelKey);
    }
    for (const cmd of actionCommands) {
      expect(translations.zh[cmd.labelKey], cmd.id).toBeTruthy();
      expect(translations.en[cmd.labelKey], cmd.id).toBeTruthy();
      expect(translations.en[cmd.labelKey], cmd.id).not.toBe(cmd.labelKey);
      expect(translations.zh[cmd.descriptionKey], cmd.id).toBeTruthy();
      expect(translations.en[cmd.descriptionKey], cmd.id).toBeTruthy();
      expect(translations.en[cmd.descriptionKey], cmd.id).not.toBe(cmd.descriptionKey);
    }
  });
});
