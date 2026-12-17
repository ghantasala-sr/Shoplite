resource "aws_security_group" "rds" {
  name        = "${var.name}-tf-rds"
  description = "Postgres from EKS nodes only"
  vpc_id      = aws_vpc.main.id

  ingress {
    description     = "Postgres from the EKS cluster security group"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_eks_cluster.main.vpc_config[0].cluster_security_group_id]
  }
}

resource "aws_db_subnet_group" "main" {
  name       = "${var.name}-tf-db"
  subnet_ids = aws_subnet.private[*].id
}

resource "aws_db_instance" "main" {
  identifier                   = "${var.name}-tf-db"
  engine                       = "postgres"
  engine_version               = var.db_engine_version
  instance_class               = var.db_instance_class
  allocated_storage            = 20
  storage_type                 = "gp3"
  username                     = "shoplite_admin"
  password                     = var.db_master_password
  db_subnet_group_name         = aws_db_subnet_group.main.name
  vpc_security_group_ids       = [aws_security_group.rds.id]
  publicly_accessible          = false
  multi_az                     = false
  backup_retention_period      = 1
  performance_insights_enabled = false
  skip_final_snapshot          = true
  deletion_protection          = false
  apply_immediately            = true
}
