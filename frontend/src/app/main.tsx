import { ConfigProvider, Spin } from 'antd'
import ruRU from 'antd/locale/ru_RU'
import { createRoot } from 'react-dom/client'
import { createHashRouter, redirect, RouterProvider } from 'react-router'
import { OfferDetail, OffersList, loadOffer, loadOffers } from '@/pages/offers'
import { RouteFailure, Shell } from './shell'
import './styles.css'

const router = createHashRouter([{
  path: '/',
  Component: Shell,
  ErrorBoundary: RouteFailure,
  HydrateFallback: () => <Spin fullscreen aria-label="Загрузка предложений" />,
  children: [
    { index: true, loader: () => redirect('/offers') },
    { path: 'offers', loader: loadOffers, Component: OffersList },
    { path: 'offers/:offerId', loader: loadOffer, Component: OfferDetail },
    { path: '*', Component: RouteFailure },
  ],
}])

createRoot(document.getElementById('root')!).render(
  <ConfigProvider locale={ruRU} theme={{ token: { colorPrimary: '#086a60', borderRadius: 8 } }}>
    <RouterProvider router={router} />
  </ConfigProvider>,
)
