import { Link } from 'react-router'
import { Card, Empty } from '../components/ui'

export default function NotFoundPage() {
  return (
    <Card title="Not found">
      <Empty>
        This page does not exist. <Link to="/">Back to the overview</Link>
      </Empty>
    </Card>
  )
}
