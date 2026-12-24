from datetime import date, datetime, timezone


from database.models import Base


def _required_values(table, seed: int) -> dict:
    values = {}
    for column in table.columns:
        if column.primary_key or column.nullable:
            continue
        if column.default is not None or column.server_default is not None:
            continue
        python_type = column.type.python_type
        if python_type is str:
            values[column.name] = f"value-{seed}-{column.name}"
        elif python_type is bool:
            values[column.name] = False
        elif python_type is int:
            values[column.name] = seed
        elif python_type is float:
            values[column.name] = float(seed)
        elif python_type is datetime:
            values[column.name] = datetime.now(timezone.utc)
        elif python_type is date:
            values[column.name] = date.today()
        else:
            raise AssertionError(
                f"Unsupported type {column.type} for "
                f"{table.name}.{column.name}"
            )
    return values


def test_delivered_product_content_can_be_added_again(sync_engine):
    table = Base.metadata.tables["auto_delivery_products"]
    available = _required_values(table, 1)
    available.update(
        {
            "account_id": 1,
            "lot_id": 10,
            "content_hash": "same-hash",
            "is_delivered": False,
        }
    )
    delivered = _required_values(table, 2)
    delivered.update(
        {
            "account_id": 1,
            "lot_id": 10,
            "content_hash": "same-hash",
            "is_delivered": True,
        }
    )

    with sync_engine.begin() as connection:
        connection.execute(table.insert().values(**available))
        connection.execute(table.insert().values(**delivered))
