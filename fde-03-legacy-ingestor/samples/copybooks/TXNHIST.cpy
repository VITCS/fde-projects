000100*****************************************************************
000200* TXNHIST  -  TRANSACTION HISTORY  RECFM=VB  LRECL=229 (225+RDW)
000300* TXN-DATE IS CYYMMDD: C=0 MEANS 19YY, C=1 MEANS 20YY            
000400*****************************************************************
000500 01  TXN-RECORD.                                                 
000600     05  TXN-CUST-ID             PIC 9(8).                       
000700     05  TXN-DATE                PIC 9(7).                       
000800     05  TXN-CODE                PIC X(3).                       
000900         88  TXN-DEPOSIT         VALUE 'DEP'.                    
001000         88  TXN-WITHDRAWAL      VALUE 'WDL'.                    
001100         88  TXN-FEE             VALUE 'FEE'.                    
001200         88  TXN-TRANSFER        VALUE 'XFR'.                    
001300     05  TXN-AMOUNT              PIC S9(7)V99 COMP-3.            
001400     05  TXN-MEMO-LEN            PIC S9(4) COMP.                 
001500     05  TXN-MEMO                PIC X                           
001600                                 OCCURS 0 TO 200 TIMES           
001700                                 DEPENDING ON TXN-MEMO-LEN.      
