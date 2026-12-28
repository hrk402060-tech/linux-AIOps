import React from 'react';
import ReactDOM from 'react-dom/client';
import { ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';

import App from './App';
import './styles.css';
import './ai-agent.css';
import './redesign.css';

// Ant Design needs resolved colors to generate its interaction palettes.
const styles = getComputedStyle(document.documentElement);
const color = (name: string): string => styles.getPropertyValue(`--ops-${name}`).trim();

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ConfigProvider
      locale={zhCN}
      theme={{
        token: {
          colorPrimary: color('primary'),
          colorInfo: color('primary'),
          colorLink: color('primary'),
          colorPrimaryBg: color('selected'),
          colorBorder: color('border'),
          colorBorderSecondary: '#eef2f7',
          colorBgLayout: color('canvas'),
          colorBgContainer: color('surface'),
          colorTextHeading: color('heading'),
          colorText: color('text'),
          colorTextSecondary: color('secondary'),
          borderRadius: 10,
          borderRadiusLG: 18,
          borderRadiusSM: 8,
          controlHeight: 40,
          fontSize: 14,
          boxShadowSecondary: '0 4px 8px rgba(15, 23, 42, 0.04), 0 24px 48px -20px rgba(15, 23, 42, 0.20)',
          fontFamily: "Inter, 'HarmonyOS Sans SC', 'PingFang SC', 'Noto Sans SC', 'Microsoft YaHei', 'Segoe UI', sans-serif",
        },
        components: {
          Button: {
            controlHeight: 40,
            fontWeight: 500,
            primaryShadow: '0 10px 22px -14px rgba(37, 99, 235, 0.65)',
            defaultShadow: 'none',
            dangerShadow: '0 10px 22px -14px rgba(190, 55, 45, 0.5)',
          },
          Menu: {
            itemColor: color('text'),
            itemHoverColor: color('primary'),
            itemHoverBg: color('hover'),
            itemSelectedColor: color('primary'),
            itemSelectedBg: color('selected'),
          },
          Table: {
            headerBg: '#f8fafc',
            headerColor: '#66758b',
            headerSplitColor: 'transparent',
            headerBorderRadius: 0,
            rowHoverBg: '#f6f9ff',
            borderColor: '#eef2f7',
            cellPaddingBlock: 14,
            cellPaddingInline: 16,
            cellFontSize: 14,
          },
          Tabs: {
            inkBarColor: color('primary'),
            itemColor: '#66758b',
            itemHoverColor: color('primary'),
            itemSelectedColor: color('primary'),
          },
        },
      }}
    >
      <App />
    </ConfigProvider>
  </React.StrictMode>,
);
