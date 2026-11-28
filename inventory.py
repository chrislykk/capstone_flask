from flask import Blueprint, redirect, render_template, request, url_for, current_app

inventory_bp = Blueprint("inventory", __name__, url_prefix="/inventory")

ITEM_STATUSES = ["In Stock", "Sold"]  # Matches the enum on tblinventoryitems

MAX_RECEIVE = 50  # One receiving form should not create more units than a delivery holds


def get_locations(cur):
    cur.execute("SELECT LocationID, LocationName FROM tbllocations ORDER BY LocationID")
    return cur.fetchall()


def get_products(cur):
    cur.execute(
        """
        SELECT ProductID, Brand, ProductDescription, ModelNumber
        FROM tblproducts
        ORDER BY Brand, ProductDescription
        """
    )
    return cur.fetchall()


@inventory_bp.route("/", methods=["GET", "POST"])
def index():
    # GET lists the units, filtered by the dropdowns in the URL
    # (e.g. /inventory/?location_id=1&status=In+Stock).
    # POST flips one unit between In Stock and Sold.
    if request.method == "POST":
        item_id = request.form.get("item_id", type=int)
        new_status = request.form.get("status", "")

        if item_id and new_status in ITEM_STATUSES:
            conn = current_app.get_connection()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE tblinventoryitems SET ItemStatus = %s WHERE InventoryItemID = %s",
                        (new_status, item_id),
                    )
                conn.commit()  # Nothing is saved until this runs
            finally:
                conn.close()

        # Keep whatever filters the page was showing
        return redirect(url_for(
            "inventory.index",
            location_id=request.form.get("location_id") or None,
            product_id=request.form.get("product_id") or None,
            status=request.form.get("filter_status") or None,
        ))

    location_id = request.args.get("location_id", type=int)
    product_id = request.args.get("product_id", type=int)
    status = request.args.get("status", "").strip()
    if status not in ITEM_STATUSES:
        status = ""

    conn = current_app.get_connection()
    try:
        with conn.cursor() as cur:
            sql = """
                SELECT i.InventoryItemID, i.SerialNumber, i.ItemStatus,
                       p.ProductID, p.Brand, p.ProductDescription, p.ModelNumber,
                       l.LocationID, l.LocationName
                FROM tblinventoryitems i
                JOIN tblproducts p ON p.ProductID = i.ProductID
                JOIN tbllocations l ON l.LocationID = i.LocationID
            """
            # Each dropdown that was used adds one condition, so they stack up
            where = []
            args = []
            if location_id:
                where.append("i.LocationID = %s")
                args.append(location_id)
            if product_id:
                where.append("i.ProductID = %s")
                args.append(product_id)
            if status:
                where.append("i.ItemStatus = %s")
                args.append(status)
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY l.LocationID, p.Brand, p.ProductDescription, i.InventoryItemID"

            cur.execute(sql, tuple(args))
            rows = cur.fetchall()

            locations = get_locations(cur)
            products = get_products(cur)
    finally:
        conn.close()

    in_stock = sum(1 for r in rows if r["ItemStatus"] == "In Stock")
    sold = sum(1 for r in rows if r["ItemStatus"] == "Sold")

    return render_template(
        "inventory.html",
        items=rows, locations=locations, products=products, statuses=ITEM_STATUSES,
        location_id=location_id, product_id=product_id, status=status,
        in_stock=in_stock, sold=sold,
    )


@inventory_bp.route("/receive", methods=["GET", "POST"])
def receive():
    # GET shows the form. POST adds one row per unit received.
    error = None
    form = {"quantity": "1"}

    conn = current_app.get_connection()
    try:
        if request.method == "POST":
            form = request.form  # keep what was typed so nothing is lost on an error
            product_id = request.form.get("product_id", type=int)
            location_id = request.form.get("location_id", type=int)
            serial_number = request.form.get("serial_number", "").strip()
            quantity = request.form.get("quantity", type=int)

            if not product_id or not location_id:
                error = "Choose a product and a branch."
            elif not quantity or quantity < 1:
                error = "Quantity must be at least 1."
            elif quantity > MAX_RECEIVE:
                error = f"Receive at most {MAX_RECEIVE} units at a time."
            elif serial_number and quantity > 1:
                # Serial numbers identify one unit, so they can't be shared
                error = "A serial number can only go on a single unit. Leave it blank to receive several."

            if not error:
                with conn.cursor() as cur:
                    # One row per physical unit, so each can be sold separately
                    cur.executemany(
                        """
                        INSERT INTO tblinventoryitems
                            (ProductID, LocationID, SerialNumber, ItemStatus)
                        VALUES (%s, %s, %s, 'In Stock')
                        """,
                        [(product_id, location_id, serial_number or None)] * quantity,
                    )
                conn.commit()  # Nothing is saved until this runs

                # Show the branch that just received the units
                return redirect(url_for("inventory.index", location_id=location_id, status="In Stock"))

        with conn.cursor() as cur:
            locations = get_locations(cur)
            products = get_products(cur)
    finally:
        conn.close()

    return render_template(
        "receive_inventory.html",
        locations=locations, products=products, error=error, form=form, max_receive=MAX_RECEIVE,
    )
