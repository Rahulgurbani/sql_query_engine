class QueryIR:
    def __init__(self):
        self.select = []
        self.from_table = None
        self.joins = []
        self.where = []
        self.order_by = []