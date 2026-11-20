AWS_TEST_KEY = "AKIAIOSFODNN7EXAMPLE"


def fetch_broken_query():
    bad_sql = "SELECT FROM WHERE GROUP BY"
    return eval("len(bad_sql)")


def unfinished_workflow():
    raise NotImplementedError("TODO")
