import { useState } from 'react'
import { Alert, Button, Layout, Menu, Spin, Typography } from 'antd'
import { Link, Outlet, useLocation, useNavigation } from 'react-router'

export function Shell() {
  const [collapsed, setCollapsed] = useState(false)
  const { pathname } = useLocation()
  const navigation = useNavigation()

  return (
    <Layout className="app-shell">
      <Layout.Header className="app-header">
        <Button
          aria-controls="app-navigation"
          aria-expanded={!collapsed}
          onClick={() => setCollapsed(!collapsed)}
        >
          {collapsed ? 'Развернуть меню' : 'Свернуть меню'}
        </Button>
        <Typography.Text className="app-brand">RSS</Typography.Text>
      </Layout.Header>
      <Layout hasSider>
        <Layout.Sider
          theme="light"
          width={248}
          collapsedWidth={0}
          collapsed={collapsed}
          className="app-sider"
        >
          <nav id="app-navigation" aria-label="Рабочие области" hidden={collapsed}>
            <Menu
              mode="inline"
              defaultOpenKeys={['external']}
              selectedKeys={pathname.startsWith('/offers') ? ['offers'] : []}
              items={[{
                key: 'external',
                label: 'Внешние сведения',
                children: [{ key: 'offers', label: <Link to="/offers">Предложения</Link> }],
              }]}
            />
          </nav>
        </Layout.Sider>
        <Layout.Content className="workspace">
          <main>
            {navigation.state === 'loading' && (
              <div role="status" className="route-progress"><Spin size="small" /> Загрузка…</div>
            )}
            <Outlet />
          </main>
        </Layout.Content>
      </Layout>
    </Layout>
  )
}

export function RouteFailure() {
  return (
    <Alert
      type="error"
      showIcon
      title="Страница недоступна"
      description={<Link to="/offers">Перейти к предложениям</Link>}
    />
  )
}
