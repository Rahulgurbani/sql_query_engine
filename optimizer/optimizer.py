from optimizer.join_elimination import eliminate_unused_joins
from optimizer.cost_optimizer import optimize_join_order


def optimize(ir, stats):
    ir = eliminate_unused_joins(ir)
    ir = optimize_join_order(ir, stats)
    return ir