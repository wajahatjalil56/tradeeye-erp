# Sales order approval

The maker creates the order in `draft`. A separate reviewer confirms it, and the order detail API returns `confirmed`. Confirmation requires the `sales.order.review` and `sales.order.confirm` grants and access to the order.

Order 6 verified this workflow in the development tenant. `test_order_admin` created the draft, `reviewer1` confirmed it, and the follow-up GET returned HTTP 200. The order is available at [Order 6 in the dashboard](http://localhost:8000/dashboard/orders/6/).
